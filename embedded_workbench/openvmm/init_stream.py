#!/usr/bin/python3.13 -IBuS
"""PID 1 in an OpenVMM Stream guest. The control NIC and video LAN are separate."""
import os
import sys
if os.getpid() != 1 or sys.argv[1:] != ["evv-stream"]:
    sys.exit("Only for the Stream initramfs")

import asyncio
import csv
import ctypes
import fcntl
import json
import logging
from pathlib import Path
import socket
import struct
import subprocess
import time
import traceback

libc = ctypes.CDLL(None, use_errno=True)
TX = Path("/app/camera_tx.py").is_file()
ROLE = "tx" if TX else "rx"
INDEX = 1 if TX else 2
GUEST_IP = "10.0.0.2"
BRIDGE = "/opt/evv/runtime/web-bridge"


def boot():
    for fs, path in (("devtmpfs","/dev"), ("proc","/proc"), ("sysfs","/sys"),
                     ("configfs","/sys/kernel/config")):
        if libc.mount(fs.encode(), path.encode(), fs.encode(), 0, None):
            raise OSError(ctypes.get_errno(), path)
    print("EVV", ROLE, os.uname().release, os.uname().machine, "boot_id",
          Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    os.environ.update(PATH="/usr/bin:/bin", HOME="/tmp", LANG="C.UTF-8",
        PYTHONPATH="/usr/lib/python3/dist-packages", PYTHONDONTWRITEBYTECODE="1",
        GST_REGISTRY="/tmp/registry.bin", GST_REGISTRY_FORK="no", GST_DEBUG="1",
        GST_PLUGIN_SYSTEM_PATH_1_0="/usr/lib/aarch64-linux-gnu/gstreamer-1.0",
        GAR_HARDWARE_DIR="/hardware", GAR_BRIDGE_HOST=GUEST_IP, GAR_BRIDGE_PORT="8080",
        GAR_BRIDGE_ALLOWED_HOSTS="127.0.0.1,localhost", GAR_HW_SIM_SOCK="/run/gar/hw_sim.sock",
        GAR_RUNTIME_DIR="/run/gar", GAR_METRICS_DIR="/run/gar/metrics")
    Path("/etc/fonts").mkdir(exist_ok=True)
    Path("/etc/fonts/fonts.conf").write_text(
        "<fontconfig><dir>/usr/share/fonts</dir><cachedir>/tmp/font-cache</cachedir></fontconfig>")
    Path("/etc/hosts").write_text("127.0.0.1 localhost\n")
    for module in ("tun", "cuse"):
        subprocess.run(["insmod", "/"+module+".ko"], executable="/usr/bin/kmod", check=True)
    sys.path[:0] = [BRIDGE, "/usr/lib/python3/dist-packages"]
    os.chdir("/app")


def network():
    def ip(*args):
        subprocess.run(["/usr/bin/ip", *args], check=True)
    for _ in range(200):
        if Path("/sys/class/net/eth0").exists():
            break
        time.sleep(.025)
    ip("link", "set", "lo", "up")
    ip("addr", "add", GUEST_IP+"/24", "dev", "eth0")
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
    import bridge
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    tap = network()
    sim = Path("/sys/kernel/config/gpio-sim/evv")
    bank = sim / "gpio-bank0"
    sim.mkdir()
    bank.mkdir()
    (bank/"num_lines").write_text(f"{max(bridge.GPIO_BY_LINE)+1}\n")
    (bank/"label").write_text("evv-sim\n")
    (sim/"live").write_text("1\n")
    chip = Path("/dev")/(bank/"chip_name").read_text().strip()
    print("EVV GPIO", chip, "CUSE", Path("/dev/cuse").is_char_device())
    tasks = [asyncio.create_task(lantern(tap)), asyncio.create_task(bridge.main())]

    async def wait_ready(check):
        for _ in range(500):
            if check():
                return
            for task in tasks:
                if task.done():
                    raise RuntimeError(f"{task.get_name()} stopped {task.result()}")
            await asyncio.sleep(.01)
        raise TimeoutError("device startup")

    await wait_ready(lambda: Path(bridge.UNIX_SOCKET_PATH).is_socket() and chip.is_char_device())
    with open("/hardware/gpio.csv") as f:
        dc = next(r["line"] for r in csv.DictReader(f) if r["name"] == "lcd_dc")
    stub = await asyncio.create_subprocess_exec("/usr/bin/ili9341-stub","-f","-s",
                                                "--devname=spidev0.0","--dc-line="+dc)
    tasks.append(asyncio.create_task(stub.wait(), name="ili9341"))
    await wait_ready(Path("/dev/spidev0.0").is_char_device)
    env = dict(os.environ)
    if TX:
        env.update(json.loads(Path("/app/environment.json").read_text()))
        # Use the built-in moving ball at the product's Standard RTP profile.
        env.update(GAR_CAMERA_WIDTH="640", GAR_CAMERA_HEIGHT="480", GAR_CAMERA_FPS="15",
                   EVV_GPIO_CHIP=str(chip), EVV_CAMERA_TEST_PATTERN="1")
        command = ["/usr/bin/python3.13","-Bu","/app/camera_tx.py"]
    else:
        env.update(EVV_STREAM_RECEIVER_ID="evv-stream-rx-sim", EVV_STREAM_DISCOVERY_PORT="5601",
                   EVV_STREAM_RX_PORT="5600", EVV_ENC_DEBOUNCE_US="0",
                   EVV_STREAM_METRICS_PATH="/run/gar/metrics/gar-stream-rx.json")
        command = ["/bin/sh","/app/hardware-run.sh","/hardware","/app/gar-stream-rx"]
    print("EVV starting", command)
    app = await asyncio.create_subprocess_exec(*command, env=env)
    tasks.append(asyncio.create_task(app.wait(), name=ROLE))
    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in done:
        raise RuntimeError(f"{task.get_name()} stopped {task.result()}")


try:
    boot()
    asyncio.run(main())
except BaseException:
    traceback.print_exc()
    time.sleep(0.4)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
