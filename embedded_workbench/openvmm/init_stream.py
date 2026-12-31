#!/usr/bin/python3.13 -IBuS
"""PID 1 in an OpenVMM Stream guest using v1 bus-scoped TCP (embedded_workbench.vbus)."""
import os
import sys
if os.getpid() != 1 or sys.argv[1:] != ["evv-stream"]:
    sys.exit("Only for the Stream initramfs")

import asyncio
import csv
import ctypes
import fcntl
import json
from pathlib import Path
import socket
import struct
import subprocess
import time
import traceback

libc = ctypes.CDLL(None, use_errno=True)
PY_ROOT = "/opt/evv/py"
SERVICES_PATH = Path("/run/evv/services.json")
SPI_PORT_FILE = Path("/run/evv/spi.port")
TX = Path("/app/camera_tx.py").is_file()
ROLE = "tx" if TX else "rx"
INDEX = 1 if TX else 2
GUEST_IP = "10.0.0.2"


def boot():
    for fs, path in (("devtmpfs", "/dev"), ("proc", "/proc"), ("sysfs", "/sys"),
                     ("configfs", "/sys/kernel/config")):
        if libc.mount(fs.encode(), path.encode(), fs.encode(), 0, None):
            raise OSError(ctypes.get_errno(), path)
    print("EVV", ROLE, os.uname().release, os.uname().machine, "boot_id",
          Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    Path("/run/evv").mkdir(parents=True, exist_ok=True)
    os.environ.update(
        PATH="/usr/bin:/bin",
        HOME="/tmp",
        LANG="C.UTF-8",
        PYTHONPATH=f"{PY_ROOT}:/usr/lib/python3/dist-packages",
        PYTHONDONTWRITEBYTECODE="1",
        GST_REGISTRY="/tmp/registry.bin",
        GST_REGISTRY_FORK="no",
        GST_DEBUG="1",
        GST_PLUGIN_SYSTEM_PATH_1_0="/usr/lib/aarch64-linux-gnu/gstreamer-1.0",
        GAR_HARDWARE_DIR="/hardware",
        GAR_RUNTIME_DIR="/run/gar",
        GAR_METRICS_DIR="/run/gar/metrics",
        EVV_SERVICES=str(SERVICES_PATH),
    )
    Path("/etc/fonts").mkdir(exist_ok=True)
    Path("/etc/fonts/fonts.conf").write_text(
        "<fontconfig><dir>/usr/share/fonts</dir><cachedir>/tmp/font-cache</cachedir></fontconfig>")
    Path("/etc/hosts").write_text("127.0.0.1 localhost\n")
    for module in ("tun", "cuse"):
        subprocess.run(["insmod", "/" + module + ".ko"], executable="/usr/bin/kmod", check=True)
    sys.path.insert(0, PY_ROOT)
    sys.path.insert(1, "/usr/lib/python3/dist-packages")
    os.chdir("/app")


def network():
    def ip(*args):
        subprocess.run(["/usr/bin/ip", *args], check=True)
    for _ in range(200):
        if Path("/sys/class/net/eth0").exists():
            break
        time.sleep(.025)
    ip("link", "set", "lo", "up")
    ip("addr", "add", GUEST_IP + "/24", "dev", "eth0")
    ip("link", "set", "eth0", "up")
    tap = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
    # TUNSETIFF, IFF_TAP | IFF_NO_PI. One complete Ethernet frame per read/write.
    fcntl.ioctl(tap, 0x400454ca, struct.pack("16sH22x", b"lan0", 0x1002))
    ip("link", "set", "lan0", "address", f"02:45:56:56:00:0{INDEX}")
    ip("addr", "add", f"192.168.77.{INDEX}/24", "broadcast", "+", "dev", "lan0")
    ip("link", "set", "lan0", "up")
    ip("route", "add", "255.255.255.255/32", "dev", "lan0", "scope", "link")
    ip("-color=never", "-br", "addr")
    ip("route", "get", "255.255.255.255")
    return tap


async def lantern(tap):
    """Full duplex point-to-point Ethernet. Only one host peer can be attached."""
    loop = asyncio.get_running_loop()
    active = False

    async def connect(reader, writer):
        nonlocal active
        if active:
            writer.close()
            return
        active = True
        writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def outgoing():
            try:
                packet = os.read(tap, 65536)
                writer.write(struct.pack("!H", len(packet)) + packet)
            except BlockingIOError:
                pass

        try:
            writer.write(b"EVV-LAN " + ROLE.encode() + b"\n")
            loop.add_reader(tap, outgoing)
            print("EVV LAN connected", ROLE)
            while True:
                size, = struct.unpack("!H", await reader.readexactly(2))
                if not 14 <= size <= 1522:
                    break
                os.write(tap, await reader.readexactly(size))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            loop.remove_reader(tap)
            active = False
            writer.close()
            print("EVV LAN disconnected", ROLE)

    async with await asyncio.start_server(connect, GUEST_IP, 9100) as server:
        await server.serve_forever()


async def main():
    from embedded_workbench.services import Services
    from embedded_workbench.vbus import (
        GpioBridgeClient,
        GpioBusAdapter,
        LinuxGpioSimBackend,
        VBusPanelServer,
        VirtualSpiLcd,
        connect_service,
        parse_gpio_csv,
    )

    tap = network()
    wiring, allowed_lines, output_lines, initial_levels = parse_gpio_csv(Path("/hardware/gpio.csv"))
    input_pulls = {
        int(spec["line"]): initial_levels[int(spec["line"])]
        for spec in wiring.values()
        if spec["direction"] == "in"
    }

    sim = Path("/sys/kernel/config/gpio-sim/evv")
    bank = sim / "gpio-bank0"
    sim.mkdir()
    bank.mkdir()
    (bank / "num_lines").write_text(f"{max(allowed_lines) + 1}\n")
    (bank / "label").write_text("evv-sim\n")
    (sim / "live").write_text("1\n")
    chip = Path("/dev") / (bank / "chip_name").read_text().strip()
    sysfs_root = next(Path("/sys/devices/platform").glob("gpio-sim.*/gpiochip*"))
    print("EVV GPIO", chip, "CUSE", Path("/dev/cuse").is_char_device())

    backend_ref = {}

    def on_drive(line, value):
        b = backend_ref.get("backend")
        if b is not None:
            b.on_drive(line, value)

    gpio_adapter = GpioBusAdapter(
        allowed_lines=allowed_lines,
        initial_levels=initial_levels,
        on_drive=on_drive,
    ).start()
    gpio_backend = LinuxGpioSimBackend(
        gpio_adapter,
        sysfs_root=sysfs_root,
        output_lines=output_lines,
        initial_pulls=input_pulls,
    ).start()
    backend_ref["backend"] = gpio_backend

    tasks = [asyncio.create_task(lantern(tap), name="lantern")]

    async def wait_ready(check):
        for _ in range(500):
            if check():
                return
            for task in tasks:
                if task.done():
                    raise RuntimeError(f"{task.get_name()} stopped {task.result()}")
            await asyncio.sleep(.01)
        raise TimeoutError("device startup")

    await wait_ready(chip.is_char_device)
    with open("/hardware/gpio.csv") as f:
        dc = next(r["line"] for r in csv.DictReader(f) if r["name"] == "lcd_dc")

    stub = await asyncio.create_subprocess_exec(
        "/usr/bin/evv-cuse-spi",
        "-f",
        "-s",
        "--devname=spidev0.0",
        "--dc-line=" + dc,
        "--listen=127.0.0.1:0",
        f"--port-file={SPI_PORT_FILE}",
    )
    tasks.append(asyncio.create_task(stub.wait(), name="evv-cuse-spi"))
    await wait_ready(lambda: Path("/dev/spidev0.0").is_char_device() and SPI_PORT_FILE.is_file())
    spi_ep = SPI_PORT_FILE.read_text(encoding="utf-8").strip()

    service_map = {
        "board.gpio": gpio_adapter.endpoint,
        "board.display-spi": spi_ep,
    }
    services = Services(service_map)
    services.publish(SERVICES_PATH)

    gpio_client = GpioBridgeClient(connect_service(services, "board.gpio"), wiring).start()
    lcd_client = VirtualSpiLcd(connect_service(services, "board.display-spi"), width=320, height=240).start()
    panel_srv = VBusPanelServer(
        host=GUEST_IP,
        port=8080,
        panel_dir=Path("/opt/evv/panel"),
        components_dir=Path("/opt/evv/components"),
        gpio=gpio_client,
        lcd=lcd_client,
        lcd_driver="ili9341",
        metrics_dir=Path("/run/gar/metrics"),
        services_map=service_map,
    ).start()
    print(f"EVV vbus panel ready on {GUEST_IP}:8080 (v1)")

    try:
        env = dict(os.environ)
        if TX:
            env.update(json.loads(Path("/app/environment.json").read_text()))
            # Use the built-in moving ball at the product's Standard RTP profile.
            env.update(GAR_CAMERA_WIDTH="640", GAR_CAMERA_HEIGHT="480", GAR_CAMERA_FPS="15",
                       EVV_GPIO_CHIP=str(chip), EVV_CAMERA_TEST_PATTERN="1")
            command = ["/usr/bin/python3.13", "-Bu", "/app/camera_tx.py"]
        else:
            env.update(EVV_STREAM_RECEIVER_ID="evv-stream-rx-sim", EVV_STREAM_DISCOVERY_PORT="5601",
                       EVV_STREAM_RX_PORT="5600", EVV_ENC_DEBOUNCE_US="0",
                       EVV_STREAM_METRICS_PATH="/run/gar/metrics/gar-stream-rx.json")
            command = ["/bin/sh", "/app/hardware-run.sh", "/hardware", "/app/gar-stream-rx"]
        print("EVV starting", command)
        app = await asyncio.create_subprocess_exec(*command, env=env)
        tasks.append(asyncio.create_task(app.wait(), name=ROLE))
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            raise RuntimeError(f"{task.get_name()} stopped {task.result()}")
    finally:
        panel_srv.close()
        lcd_client.close()
        gpio_client.close()
        gpio_backend.stop()
        gpio_adapter.close()


try:
    boot()
    asyncio.run(main())
except BaseException:
    traceback.print_exc()
    time.sleep(0.4)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
