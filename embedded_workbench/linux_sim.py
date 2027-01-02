"""Connect Linux Product processes to gpio-sim, raw v1 CUSE adapters (D), and shared vbus controllers (C)."""

from contextlib import ExitStack, contextmanager
import csv
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

from .services import Services
from .simulation import healthy, process, until
from .vbus import (
    GpioBridgeClient,
    GpioBusAdapter,
    LinuxGpioSimBackend,
    VBusPanelServer,
    VirtualPca9685,
    VirtualSpiLcd,
    connect_service,
    parse_gpio_csv,
)

CUSE_SRC = Path(__file__).resolve().parent / "vbus/cuse"

_SPI_BIN = "evv-cuse-spi"
_I2C_BIN = "evv-cuse-i2c"
_LCD_DIMS = {
    "gc9a01": (240, 240),
    "ili9341": (320, 240),
    "st7789": (135, 240),
}


def rows(directory, table):
    path = directory / f"{table}.csv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def device_specs(hardware):
    """Map every simulated I2C/SPI bus node to the raw v1 CUSE adapter binary."""
    specs = {}
    for row in rows(hardware, "i2c"):
        name = PurePosixPath(row["dev"])
        if not re.fullmatch(r"/dev/i2c-\d+", name.as_posix()):
            raise ValueError(f"Invalid simulated I2C device path: {name}")
        specs[name] = _I2C_BIN
    for row in rows(hardware, "spi"):
        name = PurePosixPath(row["dev"])
        if not re.fullmatch(r"/dev/spidev\d+\.\d+", name.as_posix()):
            raise ValueError(f"Invalid simulated SPI device path: {name}")
        if name in specs:
            raise ValueError(f"The simulator needs a separate device for each SPI binding: {name}")
        specs[name] = _SPI_BIN
    return specs


def build_devices(runtime, directory, hardware):
    """Build raw v1 CUSE adapter binaries from embedded_workbench/vbus/cuse."""
    del runtime
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    targets = sorted(set(device_specs(hardware).values()))
    for target in targets:
        subprocess.run(
            ["make", "-C", str(CUSE_SRC), f"BIN_DIR={directory}", str(directory / target)],
            check=True,
        )


def with_loopback_network(command):
    """Run the app's discovery or streaming sockets in a fresh network namespace."""
    return ["unshare", "--net", "--", "/bin/sh", "-c", 'ip link set lo up && exec "$@"',
            "evv-loopback", *command]


@contextmanager
def gpio_bank(line_count):
    configfs = Path("/sys/kernel/config/gpio-sim")
    if not configfs.is_dir():
        raise ValueError("Enable gpio-sim and mount configfs in this Linux guest")
    if list(Path("/sys/devices/platform").glob("gpio-sim.*")):
        raise ValueError("Remove the existing simulated GPIO bank before starting this Product")
    chip = configfs / f"evv-{os.getpid()}"
    chip.mkdir()
    bank = chip / "gpio-bank0"
    try:
        bank.mkdir()
        (bank / "num_lines").write_text(f"{line_count}\n")
        (bank / "label").write_text("evv-sim\n")
        (chip / "live").write_text("1\n")
        device = Path("/dev") / (bank / "chip_name").read_text().strip()
        until(lambda: device.is_char_device())
        yield device
    finally:
        if (chip / "live").read_text().strip() == "1":
            (chip / "live").write_text("0\n")
        if bank.is_dir():
            bank.rmdir()
        chip.rmdir()


def checked_cuse(node):
    if not node.is_char_device():
        return False
    device = node.stat().st_rdev
    sysfs = Path(f"/sys/dev/char/{os.major(device)}:{os.minor(device)}")
    return sysfs.resolve().parent.name == "cuse"


def _service_key(path):
    return f"board.{path.name.replace('_', '-')}"


class LinuxSimulation:
    """Create virtual Linux device nodes and expose them exclusively via v1 bus-scoped TCP."""

    def __init__(self, stack, *, runtime, hardware, binaries, port, fixed_gpio=False):
        if sys.platform != "linux" or os.geteuid() != 0:
            raise ValueError("Virtual Linux devices require root in a Linux simulator guest")
        import fcntl

        self.stack = stack
        self.runtime = Path(runtime)
        self.port = port
        self.children = []
        self.bus_endpoints = {}
        self.gpio_adapter = None
        self.gpio_client = None
        self.pca9685_client = None
        self.lcd_client = None
        self.panel_server = None

        state = Path("/run/embedded-workbench")
        state.mkdir(mode=0o755, exist_ok=True)
        info = state.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError(f"Expected a root-owned simulator lock directory: {state}")
        lock = stack.enter_context((state / "linux-devices.lock").open("ab"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("An Embedded Workbench virtual-device session is already running") from error

        self.directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="evv-linux-")))
        self.hardware = self.directory / "hardware"
        self.hardware.mkdir()
        self.services_path = self.directory / "services.json"
        self.env = dict(os.environ)
        self.env.update(
            EVV_SERVICES=str(self.services_path),
            EVV_RUNTIME_DIR=str(self.directory),
            EVV_HARDWARE_DIR=str(self.hardware),
            EVV_PANEL_PORT=str(port),
            PYTHONDONTWRITEBYTECODE="1",
        )
        self.chip = None
        gpio = rows(hardware, "gpio")
        if gpio:
            self.chip = stack.enter_context(gpio_bank(1 + max(int(row["line"]) for row in gpio)))
            for row in gpio:
                if fixed_gpio and row["chip"] != str(self.chip):
                    raise ValueError(f"App expects {row['chip']}, but the simulated chip is {self.chip}")
                row["chip"] = str(self.chip)
            with (self.hardware / "gpio.csv").open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=gpio[0])
                writer.writeheader()
                writer.writerows(gpio)
        for table in ("spi", "i2c", "video"):
            source = hardware / f"{table}.csv"
            if source.is_file():
                (self.hardware / source.name).write_bytes(source.read_bytes())

        self.specs = device_specs(hardware)
        self.binaries = Path(binaries)
        for path, stub in self.specs.items():
            node = Path(path.as_posix())
            if node.exists() or node.is_symlink():
                raise ValueError(f"Device already exists: {path}. Use a guest without physical peripherals.")
            if not (self.binaries / stub).is_file():
                raise ValueError(f"Missing raw CUSE adapter {stub}. Run evv sim build first.")
        self.display_line = next(
            (row["line"] for row in gpio if row["name"] in {"lcd_dc", "display_dc"}), None,
        )
        if self.specs and not Path("/dev/cuse").is_char_device():
            subprocess.run(["/usr/sbin/modprobe", "cuse"], check=True)

    def launch(self, command, *, env=None, cwd=None):
        child = self.stack.enter_context(process(command, env={**self.env, **(env or {})}, cwd=cwd))
        self.children.append(child)
        return child

    def start_stubs(self):
        """Launch raw v1 CUSE adapters (D) and record their bound tcp:// endpoints."""
        port_files = {}
        for path, stub in self.specs.items():
            port_file = self.directory / f"{path.name}.endpoint"
            port_files[path] = port_file
            command = [
                str(self.binaries / stub),
                "-f", "-s",
                f"--devname={path.name}",
                "--listen=127.0.0.1:0",
                f"--port-file={port_file}",
            ]
            if stub == _SPI_BIN and self.display_line is not None:
                command.append(f"--dc-line={self.display_line}")
            self.launch(command)
        for path, port_file in port_files.items():
            node = Path(path.as_posix())
            until(lambda p=node, pf=port_file: checked_cuse(p) and pf.is_file(), children=self.children)
            endpoint = port_file.read_text(encoding="utf-8").strip()
            self.bus_endpoints[_service_key(path)] = endpoint

    def _publish_services(self):
        services = Services(self.bus_endpoints)
        services.publish(self.services_path)
        return services

    def start_bridge(self, panel=None, *, extra_env=None, extra_get=None, extra_post=None, service_name="board.gpio"):
        """Start GPIO adapter D, publish all v1 bus endpoints, attach shared virtual ICs C, and start WebPanel."""
        del extra_env
        gpio_csv = self.hardware / "gpio.csv"
        if gpio_csv.is_file():
            roots = list(Path("/sys/devices/platform").glob("gpio-sim.*/gpiochip*"))
            if not roots:
                raise ValueError("gpio-sim sysfs directory not found")
            wiring, allowed_lines, output_lines, initial_levels = parse_gpio_csv(gpio_csv)
            backend_ref = {}

            def on_drive(line, value):
                backend = backend_ref.get("backend")
                if backend is not None:
                    backend.on_drive(line, value)

            adapter = GpioBusAdapter(
                allowed_lines=allowed_lines,
                initial_levels=initial_levels,
                on_drive=on_drive,
            ).start()
            self.stack.callback(adapter.close)
            self.gpio_adapter = adapter
            self.bus_endpoints[service_name] = adapter.endpoint

            initial_pulls = {line: lvl for line, lvl in initial_levels.items() if line not in output_lines}
            backend = LinuxGpioSimBackend(
                adapter,
                sysfs_root=roots[0],
                output_lines=output_lines,
                initial_pulls=initial_pulls,
            ).start()
            backend_ref["backend"] = backend
            self.stack.callback(backend.stop)

        if not self.bus_endpoints:
            raise ValueError("No v1 bus adapters are active for this Product")
        services = self._publish_services()

        if gpio_csv.is_file():
            gpio_client = GpioBridgeClient(connect_service(services, service_name), wiring).start()
            self.stack.callback(gpio_client.close)
            self.gpio_client = gpio_client

        # Attach shared virtual ICs (C) to any started raw CUSE I2C / SPI adapters (D).
        for row in rows(self.hardware, "i2c"):
            driver = (row.get("sim") or row.get("driver") or "").lower()
            key = _service_key(Path(row["dev"]))
            if driver == "pca9685" and key in self.bus_endpoints:
                addr = int(row.get("address") or row.get("addr") or "0x40", 0)
                pca = VirtualPca9685(connect_service(services, key), address=addr).start()
                self.stack.callback(pca.close)
                self.pca9685_client = pca

        lcd_driver = None
        for row in rows(self.hardware, "spi"):
            driver = (row.get("sim") or row.get("driver") or "").lower()
            key = _service_key(Path(row["dev"]))
            if driver in _LCD_DIMS and key in self.bus_endpoints:
                w, h = _LCD_DIMS[driver]
                lcd = VirtualSpiLcd(connect_service(services, key), width=w, height=h).start()
                self.stack.callback(lcd.close)
                self.lcd_client = lcd
                lcd_driver = driver

        components_dir = self.runtime.parents[2] / "web-simulator/components"
        panel_server = VBusPanelServer(
            host="127.0.0.1",
            port=self.port,
            panel_dir=panel,
            components_dir=components_dir if components_dir.is_dir() else None,
            gpio=self.gpio_client,
            pca9685=self.pca9685_client,
            lcd=self.lcd_client,
            lcd_driver=lcd_driver,
            services_map=dict(self.bus_endpoints),
            metrics_dir=self.directory,
            extra_get=extra_get,
            extra_post=extra_post,
        ).start()
        self.stack.callback(panel_server.close)
        self.panel_server = panel_server

        until(lambda: healthy(self.url("/api/state")), children=self.children)

    def url(self, path="/"):
        return f"http://127.0.0.1:{self.port}{path}"

    def wait(self):
        while True:
            for child in self.children:
                if child.poll() is not None:
                    raise RuntimeError(f"Simulator process exited ({child.returncode}): {child.args[0]}")
            time.sleep(0.2)


@contextmanager
def local_devices(**kwargs):
    def terminate(*_):
        raise KeyboardInterrupt

    handler = signal.signal(signal.SIGTERM, terminate)
    try:
        with ExitStack() as stack:
            yield LinuxSimulation(stack, **kwargs)
    finally:
        signal.signal(signal.SIGTERM, handler)
