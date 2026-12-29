#!/usr/bin/python3.13 -IBuS
"""PID 1 for the RAM-only Blink guest. GPIO is driven by the original product and bridge."""
import os
import sys

if os.getpid() != 1 or sys.argv[1:] != ["evv-openvmm-blink"]:
    sys.exit("Only for the EvvBlink OpenVMM initramfs")

import ctypes
import hashlib
import json
import logging
import subprocess
import time
import traceback
from pathlib import Path

libc = ctypes.CDLL(None, use_errno=True)
WEB = "/opt/evv/runtime/web-bridge"


def mount(kind, target):
    if libc.mount(kind.encode(), target.encode(), kind.encode(), 0, None):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def wait_for(fn, label):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        obj = fn()
        if obj:
            return obj
        time.sleep(0.025)
    raise TimeoutError(label)


def run():
    for fs, dest in (("devtmpfs", "/dev"), ("proc", "/proc"), ("sysfs", "/sys"),
                     ("configfs", "/sys/kernel/config")):
        mount(fs, dest)
    print("EVV kernel", os.uname().release, os.uname().machine,
          "boot_id", Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    cfg_path = Path("/hardware/guest.json")
    cfg = json.loads(cfg_path.read_text()) if cfg_path.is_file() else {}
    port = str(cfg.get("port", 8791))
    use_env_chip = bool(cfg.get("use_env_chip", False))

    checksum = hashlib.sha256(Path("/blink").read_bytes()).hexdigest()
    sums = Path("/SHA256SUMS").read_text().splitlines()
    if checksum + "  blink" not in sums:
        raise ValueError("Guest Blink SHA-256 mismatch")
    print("EVV guest verified /blink sha256=" + checksum)

    sys.path[:0] = [WEB, "/usr/lib/python3/dist-packages"]
    os.environ.update(GAR_HARDWARE_DIR="/hardware", GAR_BRIDGE_HOST="0.0.0.0",
                      GAR_BRIDGE_PORT=port, GAR_BRIDGE_ALLOWED_HOSTS="localhost,127.0.0.1")
    import asyncio
    import bridge
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    def ip(*args):
        subprocess.run(["/usr/bin/ip", *args], check=True)
    nic = wait_for(lambda: next((p.name for p in Path("/sys/class/net").iterdir()
                                 if p.name != "lo"), None), "no virtual NIC")
    ip("link", "set", "lo", "up")
    ip("addr", "add", "10.0.0.2/24", "dev", nic)
    ip("link", "set", nic, "up")
    ip("-color=never", "-br", "addr")

    sim = Path("/sys/kernel/config/gpio-sim/evv-blink")
    bank = sim / "gpio-bank0"
    sim.mkdir()
    bank.mkdir()
    (bank / "num_lines").write_text(str(max(bridge.GPIO_BY_LINE) + 1) + "\n")
    (bank / "label").write_text("evv-sim\n")
    (sim / "live").write_text("1\n")
    chip = Path("/dev") / (bank / "chip_name").read_text().strip()
    wait_for(chip.is_char_device, str(chip))
    print("EVV gpio-sim", chip, sorted(bridge.GPIO_BY_LINE))

    async def serve():
        service = asyncio.create_task(bridge.main())
        try:
            for _ in range(300):
                if service.done():
                    await service
                    raise RuntimeError("Bridge stopped early")
                if Path(bridge.UNIX_SOCKET_PATH).is_socket():
                    break
                await asyncio.sleep(0.01)
            else:
                raise TimeoutError("bridge socket")
            if use_env_chip:
                env = dict(os.environ, EVV_SIM_CHIP=str(chip))
                blink = await asyncio.create_subprocess_exec("/blink", env=env)
            else:
                blink = await asyncio.create_subprocess_exec("/blink", "--gpiochip", str(chip))
            exe = os.readlink(f"/proc/{blink.pid}/exe")
            os.write(1, f"EVV running {exe} pid {blink.pid}\n".encode())
            done, _ = await asyncio.wait([service, asyncio.create_task(blink.wait())],
                                         return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                raise RuntimeError(f"Bridge or Blink exited: {task.result()}")
        finally:
            service.cancel()

    asyncio.run(serve())


try:
    run()
except BaseException:
    traceback.print_exc()
    time.sleep(0.3)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
