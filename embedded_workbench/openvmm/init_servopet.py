#!/usr/bin/python3.13 -IBuS
"""PID 1 for the RAM-only ServoPet guest using v1 bus-scoped TCP (embedded_workbench.vbus)."""
import os
import sys

if os.getpid() != 1 or sys.argv[1:] != ["evv-openvmm-servopet"]:
    sys.exit("Only for the EvvServoPet OpenVMM initramfs")

import csv
import ctypes
import hashlib
import json
import signal
import subprocess
import threading
import time
import traceback
from pathlib import Path

libc = ctypes.CDLL(None, use_errno=True)
PY_ROOT = "/opt/evv/py"
PROD = Path("/opt/evv/product")
BIN = Path("/opt/evv/bin")
PANEL_DIR = Path("/opt/evv/panel")
COMPONENTS_DIR = Path("/opt/evv/components")
SERVICES_PATH = Path("/run/evv/services.json")
PORT_FILE = Path("/run/evv/i2c.port")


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


def read_endpoint(path, timeout=15):
    def _read():
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8").strip()
        return text if text.startswith("tcp://") else None

    return wait_for(_read, f"endpoint in {path}", timeout=timeout)


def run():
    for fs, dest in (("devtmpfs", "/dev"), ("proc", "/proc"), ("sysfs", "/sys"),
                     ("configfs", "/sys/kernel/config")):
        mount(fs, dest)
    print("EVV kernel", os.uname().release, os.uname().machine,
          "boot_id", Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    cfg = json.loads(Path("/hardware/guest.json").read_text())
    port = int(cfg["port"])
    ctl = BIN / "gar-servoctl"
    build_id = hashlib.sha256(ctl.read_bytes()).hexdigest()
    print(f"EVV guest verified /opt/evv/bin/gar-servoctl sha256={build_id}")

    sys.path.insert(0, PY_ROOT)
    from embedded_workbench.services import Services
    from embedded_workbench.vbus import VBusPanelServer, VirtualPca9685, connect_service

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
    i2c_addr = int(i2c_rows[0].get("address") or "0x40", 0)

    Path("/run/evv").mkdir(parents=True, exist_ok=True)
    Path("/run/gar/metrics").mkdir(parents=True, exist_ok=True)
    ctl_env = dict(
        os.environ,
        PATH="/usr/bin:/bin",
        HOME="/tmp",
        LANG="C.UTF-8",
        GAR_HARDWARE_DIR=str(PROD / "hardware"),
        EVV_I2C_CONFIG=str(PROD / "hardware/i2c.csv"),
        EVV_SERVO_CONFIG=str(PROD / "hardware/servo-calibration.csv"),
        GAR_RUNTIME_DIR="/run/gar",
        GAR_METRICS_DIR="/run/gar/metrics",
        EVV_PRODUCT_ROOT=str(PROD),
        EVV_SERVOCTL=str(ctl),
        EVV_SERVO_STOP_FILE="/run/gar/servo.stop",
        EVV_BUILD_ID=build_id,
    )

    cuse_proc = subprocess.Popen(
        [
            str(BIN / "evv-cuse-i2c"),
            "-f",
            "-s",
            f"--devname={i2c_dev.name}",
            "--listen=127.0.0.1:0",
            f"--port-file={PORT_FILE}",
        ],
        env=ctl_env,
    )
    try:
        endpoint = read_endpoint(PORT_FILE)
        wait_for(lambda: checked_cuse(i2c_dev), f"CUSE device {i2c_dev}")
        print(f"EVV CUSE {i2c_dev} ready ({endpoint})")

        services = Services({"board.i2c": endpoint})
        services.publish(SERVICES_PATH)

        state_lock = threading.Lock()
        motion_status = {"action": "stop", "running": False, "error": None}
        cancel_event = threading.Event()
        active_proc = {"proc": None}
        active_thread = {"thread": None}

        def run_cli(*args):
            proc = subprocess.Popen(
                [str(ctl), *args],
                env=ctl_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            with state_lock:
                active_proc["proc"] = proc
            try:
                out, _ = proc.communicate(timeout=15)
                if proc.returncode and not cancel_event.is_set():
                    raise RuntimeError(out.decode(errors="replace")[-1500:])
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                raise RuntimeError("gar-servoctl timed out")
            finally:
                with state_lock:
                    if active_proc["proc"] is proc:
                        active_proc["proc"] = None

        def stop_motion():
            cancel_event.set()
            with state_lock:
                proc = active_proc["proc"]
                th = active_thread["thread"]
            if proc is not None and proc.poll() is None:
                try:
                    proc.send_signal(signal.SIGTERM)
                except OSError:
                    pass
            if th is not None and th.is_alive():
                th.join(timeout=4.0)
            active_thread["thread"] = None
            cancel_event.clear()
            try:
                run_cli("off", "all")
            except Exception as exc:
                motion_status["error"] = str(exc)
            with state_lock:
                motion_status.update(action="stop", running=False)

        def motion_worker(action):
            with state_lock:
                motion_status.update(action=action, running=True, error=None)
            try:
                run_cli("neutral", "all", "--hold-ms", "1000", "--ack-all")
                if action == "air-walk" and not cancel_event.is_set():
                    run_cli(
                        "air-walk", "--amplitude", "250", "--cycles", "3",
                        "--step-ms", "500", "--pause-ms", "100", "--ack-all",
                        "--ack-neutral-known", "--body-lifted",
                    )
            except Exception as exc:
                if not cancel_event.is_set():
                    with state_lock:
                        motion_status["error"] = str(exc)
            finally:
                with state_lock:
                    motion_status["running"] = False

        def extra_get(path, handler):
            if path == "/api/simulation":
                with state_lock:
                    payload = dict(
                        motion_status,
                        backend="VirtualBox / C / CUSE I2C",
                        buildId=build_id,
                        pid=os.getpid(),
                    )
                handler._reply_json(payload)
                return True
            if path == "/vm-panel.js":
                f = PANEL_DIR / "vm-panel.js"
                if f.is_file():
                    handler._reply_bytes(f.read_bytes(), "text/javascript; charset=utf-8")
                    return True
            return False

        def extra_post(path, data, handler):
            if path != "/api/simulation":
                return False
            action = data.get("action")
            if action not in ("neutral", "air-walk", "stop"):
                handler._reply_json({"ok": False, "error": "Unsupported simulation action"}, 400)
                return True
            stop_motion()
            if action != "stop":
                th = threading.Thread(target=motion_worker, args=(action,), daemon=True)
                with state_lock:
                    motion_status.update(action=action, running=True, error=None)
                    active_thread["thread"] = th
                th.start()
            handler._reply_json({"ok": True})
            return True

        with VirtualPca9685(connect_service(services, "board.i2c"), address=i2c_addr) as pca:
            with VBusPanelServer(
                host="0.0.0.0",
                port=port,
                panel_dir=PANEL_DIR,
                components_dir=COMPONENTS_DIR,
                pca9685=pca,
                services_map={"board.i2c": endpoint},
                extra_get=extra_get,
                extra_post=extra_post,
            ):
                os.write(1, f"EVV servopet running pid {os.getpid()} port {port} (vbus v1)\n".encode())
                code = cuse_proc.wait()
                raise RuntimeError(f"evv-cuse-i2c exited: {code}")
    finally:
        if cuse_proc.poll() is None:
            cuse_proc.terminate()
            try:
                cuse_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                cuse_proc.kill()
                cuse_proc.wait()


try:
    run()
except BaseException:
    traceback.print_exc()
    time.sleep(0.3)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
