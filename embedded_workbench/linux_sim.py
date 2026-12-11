"""Connect Product processes to gpio-sim and the pinned Linux device stubs."""

from contextlib import ExitStack, contextmanager
import csv
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

from .simulation import healthy, process, until

_SPI_DRIVERS = {
    "gc9a01": "gc9a01-stub",
    "ili9341": "ili9341-stub",
    "mfrc522": "spi-stub",
}


def rows(directory, table):
    path = directory / f"{table}.csv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def device_specs(hardware):
    specs = {}
    for row in rows(hardware, "i2c"):
        name = Path(row["dev"])
        if not re.fullmatch(r"/dev/i2c-\d+", str(name)):
            raise ValueError(f"Invalid simulated I2C device path: {name}")
        specs[name] = "i2c-stub"
    for row in rows(hardware, "spi"):
        name = Path(row["dev"])
        if not re.fullmatch(r"/dev/spidev\d+\.\d+", str(name)):
            raise ValueError(f"Invalid simulated SPI device path: {name}")
        if name in specs:
            raise ValueError(f"The simulator needs a separate device for each SPI binding: {name}")
        specs[name] = _SPI_DRIVERS[row.get("sim") or row["driver"]]
    return specs


def build_devices(runtime, directory, hardware):
    directory.mkdir(parents=True, exist_ok=True)
    for stub in sorted(set(device_specs(hardware).values())):
        subprocess.run(["make", "-C", str(runtime / stub), f"BIN={directory / stub}"], check=True)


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


class LinuxSimulation:
    """Create only the device nodes described by the Product's simulation CSVs."""

    def __init__(self, stack, *, runtime, hardware, binaries, port, fixed_gpio=False):
        if sys.platform != "linux" or os.geteuid() != 0:
            raise ValueError("Virtual Linux devices require root in a Linux simulator guest")
        import fcntl

        self.stack = stack
        self.runtime = runtime
        self.port = port
        self.children = []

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
        self.socket = self.directory / "hardware.sock"
        self.env = dict(os.environ)
        self.env.update(
            GAR_HW_SIM_SOCK=str(self.socket),
            GAR_RUNTIME_DIR=str(self.directory),
            GAR_HARDWARE_DIR=str(self.hardware),
            GAR_METRICS_DIR=str(self.directory),
            GAR_BRIDGE_HOST="127.0.0.1",
            GAR_BRIDGE_PORT=str(port),
            GAR_BRIDGE_ALLOWED_HOSTS="127.0.0.1,localhost",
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
        self.binaries = binaries
        for path, stub in self.specs.items():
            if path.exists() or path.is_symlink():
                raise ValueError(f"Device already exists: {path}. Use a guest without physical peripherals.")
            if not (binaries / stub).is_file():
                raise ValueError(f"Missing simulator stub {stub}. Run evv product build --for simulation first.")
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
        for path, stub in self.specs.items():
            command = [str(self.binaries / stub), "-f", "-s", f"--devname={path.name}"]
            if stub in {"gc9a01-stub", "ili9341-stub"}:
                if self.display_line is None:
                    raise ValueError("A simulated display requires a D/C GPIO line")
                command.append(f"--dc-line={self.display_line}")
            self.launch(command)
        for path in self.specs:
            until(lambda: checked_cuse(path), children=self.children)

    def start_bridge(self, panel=None, *, extra_env=None):
        # Select the Product panel without changing the legacy host's /etc configuration.
        command = [
            sys.executable, "-c",
            "import asyncio,sys; from pathlib import Path; "
            "sys.path.insert(0,sys.argv[1]); import bridge; "
            "bridge.PANEL_DIR_CONFIG=Path(sys.argv[2]); "
            "bridge.PANEL_DIR=Path(sys.argv[3]); asyncio.run(bridge.main())",
            str(self.runtime / "web-bridge"), str(self.directory / "panel-dir"),
            str(panel if panel else self.runtime / "web-bridge/panel"),
        ]
        self.launch(command, env=extra_env)
        until(lambda: self.socket.is_socket() and healthy(self.url("/api/state")), children=self.children)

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
