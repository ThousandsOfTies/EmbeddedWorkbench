#!/usr/bin/python3.13 -IBuS
"""PID 1 for the RAM-only Blink guest using v1 bus-scoped TCP (embedded_workbench.vbus)."""
import os
import sys

if os.getpid() != 1 or sys.argv[1:] != ["evv-openvmm-blink"]:
    sys.exit("Only for the EvvBlink OpenVMM initramfs")

import ctypes
import hashlib
import json
import subprocess
import time
import traceback
from pathlib import Path

libc = ctypes.CDLL(None, use_errno=True)
PY_ROOT = "/opt/evv/py"
PANEL_DIR = Path("/opt/evv/panel")
COMPONENTS_DIR = Path("/opt/evv/components")
SERVICES_PATH = Path("/run/evv/services.json")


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
    port = int(cfg.get("port", 8791))
    use_env_chip = bool(cfg.get("use_env_chip", False))

    checksum = hashlib.sha256(Path("/blink").read_bytes()).hexdigest()
    sums = Path("/SHA256SUMS").read_text().splitlines()
    if checksum + "  blink" not in sums:
        raise ValueError("Guest Blink SHA-256 mismatch")
    print("EVV guest verified /blink sha256=" + checksum)

    sys.path.insert(0, PY_ROOT)
    from embedded_workbench.vbus import (
        GpioBridgeClient,
        GpioBusAdapter,
        LinuxGpioSimBackend,
        VBusPanelServer,
        VBusSession,
        connect_service,
        parse_gpio_csv,
    )

    def ip(*args):
        subprocess.run(["/usr/bin/ip", *args], check=True)
    nic = wait_for(lambda: next((p.name for p in Path("/sys/class/net").iterdir()
                                 if p.name != "lo"), None), "no virtual NIC")
    ip("link", "set", "lo", "up")
    ip("addr", "add", "10.0.0.2/24", "dev", nic)
    ip("link", "set", nic, "up")
    ip("-color=never", "-br", "addr")

    wiring, allowed_lines, output_lines, initial_levels = parse_gpio_csv(Path("/hardware/gpio.csv"))

    sim = Path("/sys/kernel/config/gpio-sim/evv-blink")
    bank = sim / "gpio-bank0"
    sim.mkdir()
    bank.mkdir()
    (bank / "num_lines").write_text(str(max(allowed_lines) + 1) + "\n")
    (bank / "label").write_text("evv-sim\n")
    (sim / "live").write_text("1\n")
    chip = Path("/dev") / (bank / "chip_name").read_text().strip()
    wait_for(chip.is_char_device, str(chip))
    sysfs_root = next(Path("/sys/devices/platform").glob("gpio-sim.*/gpiochip*"))
    print("EVV gpio-sim", chip, sorted(allowed_lines))

    backend_ref = {}

    def on_drive(line, value):
        backend = backend_ref.get("backend")
        if backend is not None:
            backend.on_drive(line, value)

    adapter = GpioBusAdapter(
        allowed_lines=allowed_lines,
        initial_levels=initial_levels,
        on_drive=on_drive,
    )
    SERVICES_PATH.parent.mkdir(parents=True, exist_ok=True)
    service_name = "board.gpio"
    with VBusSession({service_name: adapter}, SERVICES_PATH) as services:
        backend = LinuxGpioSimBackend(adapter, sysfs_root=sysfs_root, output_lines=output_lines).start()
        backend_ref["backend"] = backend
        try:
            with GpioBridgeClient(connect_service(services, service_name), wiring) as gpio_client:
                with VBusPanelServer(
                    host="0.0.0.0",
                    port=port,
                    panel_dir=PANEL_DIR,
                    components_dir=COMPONENTS_DIR,
                    gpio=gpio_client,
                    services_map={service_name: adapter.endpoint},
                ):
                    if use_env_chip:
                        env = dict(os.environ, EVV_SIM_CHIP=str(chip), EVV_SERVICES=str(SERVICES_PATH))
                        blink = subprocess.Popen(["/blink"], env=env)
                    else:
                        env = dict(os.environ, EVV_SERVICES=str(SERVICES_PATH))
                        blink = subprocess.Popen(["/blink", "--gpiochip", str(chip)], env=env)
                    exe = os.readlink(f"/proc/{blink.pid}/exe")
                    os.write(1, f"EVV running {exe} pid {blink.pid} (vbus v1)\n".encode())
                    code = blink.wait()
                    raise RuntimeError(f"Blink exited: {code}")
        finally:
            backend.stop()


try:
    run()
except BaseException:
    traceback.print_exc()
    time.sleep(0.3)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
