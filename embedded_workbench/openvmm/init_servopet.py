#!/usr/bin/python3.13 -IBuS
"""PID 1 for the RAM-only ServoPet guest. Drives virtual PCA9685 over CUSE I2C."""
import os
import sys

if os.getpid() != 1 or sys.argv[1:] != ["evv-openvmm-servopet"]:
    sys.exit("Only for the EvvServoPet OpenVMM initramfs")

import asyncio
import csv
import ctypes
import hashlib
import json
import logging
import subprocess
import time
import traceback
from pathlib import Path

libc = ctypes.CDLL(None, use_errno=True)
PROD = Path("/opt/evv/product")
BIN = Path("/opt/evv/bin")


def mount(kind, target):
    if libc.mount(kind.encode(), target.encode(), kind.encode(), 0, None):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def wait_for(fn, label, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        obj = fn()
        if obj:
            return obj
        time.sleep(0.025)
    raise TimeoutError(label)


def checked_cuse(node):
    if not node.is_char_device():
        return False
    dev = node.stat().st_rdev
    sysfs = Path(f"/sys/dev/char/{os.major(dev)}:{os.minor(dev)}")
    return sysfs.resolve().parent.name == "cuse"


def run():
    for fs, dest in (("devtmpfs", "/dev"), ("proc", "/proc"), ("sysfs", "/sys"),
                     ("configfs", "/sys/kernel/config")):
        mount(fs, dest)
    print("EVV kernel", os.uname().release, os.uname().machine,
          "boot_id", Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    cfg = json.loads(Path("/hardware/guest.json").read_text())
    port = str(cfg["port"])
    ctl = BIN / "gar-servoctl"
    build_id = hashlib.sha256(ctl.read_bytes()).hexdigest()
    print(f"EVV guest verified /opt/evv/bin/gar-servoctl sha256={build_id}")

    subprocess.run(["insmod", "/cuse.ko"], executable="/usr/bin/kmod", check=True)
    wait_for(Path("/dev/cuse").is_char_device, "/dev/cuse")

    def ip(*args):
        subprocess.run(["/usr/bin/ip", *args], check=True)
    nic = wait_for(lambda: next((p.name for p in Path("/sys/class/net").iterdir()
                                 if p.name != "lo"), None), "no virtual NIC")
    ip("link", "set", "lo", "up")
    ip("addr", "add", "10.0.0.2/24", "dev", nic)
    ip("link", "set", nic, "up")
    ip("-color=never", "-br", "addr")

    with (PROD / "hardware/i2c.csv").open(newline="", encoding="utf-8") as stream:
        i2c_rows = list(csv.DictReader(stream))
    if len(i2c_rows) != 1:
        raise ValueError("Expected one I2C device row")
    i2c_dev = Path(i2c_rows[0]["dev"])

    Path("/run/gar/metrics").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(
        PATH="/usr/bin:/bin",
        HOME="/tmp",
        LANG="C.UTF-8",
        PYTHONPATH="/usr/lib/python3/dist-packages",
        PYTHONDONTWRITEBYTECODE="1",
        GAR_HARDWARE_DIR=str(PROD / "hardware"),
        GAR_BRIDGE_HOST="0.0.0.0",
        GAR_BRIDGE_PORT=port,
        GAR_BRIDGE_ALLOWED_HOSTS="127.0.0.1,localhost",
        GAR_HW_SIM_SOCK="/run/gar/hw_sim.sock",
        GAR_RUNTIME_DIR="/run/gar",
        GAR_METRICS_DIR="/run/gar/metrics",
        EVV_PRODUCT_ROOT=str(PROD),
        EVV_SERVOCTL=str(ctl),
        EVV_SERVO_STOP_FILE="/run/gar/servo.stop",
        EVV_BUILD_ID=build_id,
        EVV_PANEL_PORT=port,
    )
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    async def serve():
        stub = await asyncio.create_subprocess_exec(
            str(BIN / "i2c-stub"), "-f", "-s", f"--devname={i2c_dev.name}", env=env
        )
        tasks = [asyncio.create_task(stub.wait(), name="i2c-stub")]
        for _ in range(400):
            if checked_cuse(i2c_dev):
                break
            if tasks[0].done():
                raise RuntimeError(f"i2c-stub exited early: {tasks[0].result()}")
            await asyncio.sleep(0.025)
        else:
            raise TimeoutError(f"CUSE device {i2c_dev} did not appear")
        print(f"EVV CUSE {i2c_dev} ready")

        server = await asyncio.create_subprocess_exec(
            "/usr/bin/python3.13", "-u", "-B",
            str(PROD / "repos/app/simulation/server.py"),
            cwd=str(PROD), env=env,
        )
        tasks.append(asyncio.create_task(server.wait(), name="servopet-server"))
        os.write(1, f"EVV servopet running pid {server.pid} port {port}\n".encode())
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            raise RuntimeError(f"{task.get_name()} exited: {task.result()}")

    asyncio.run(serve())


try:
    run()
except BaseException:
    traceback.print_exc()
    time.sleep(0.3)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
