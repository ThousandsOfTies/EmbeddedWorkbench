"""Start, check or stop the local EvvBlink-RPI5 guest from Windows."""
import argparse
import json
import msvcrt
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from datetime import datetime
from urllib.request import ProxyHandler, build_opener

from runtime import verify_inputs, HERE, IMAGE, IMAGE_HASH, VMM, VMM_HASH, digest

ROOT = HERE.parent
GUEST = HERE / "blink"
PRODUCT = ROOT / "EvvBlink-RPI5"
INITRD = GUEST / "blink.cpio.gz"
PORT = 8791
URL = f"http://127.0.0.1:{PORT}"
LOGS = GUEST / "logs"
LOCK = GUEST / "vm.lock"
STOP = GUEST / "stop.request"
CURRENT = GUEST / "current.txt"
HTTP = build_opener(ProxyHandler({}))


def verify():
    if digest(VMM) != VMM_HASH or digest(IMAGE) != IMAGE_HASH:
        raise SystemExit("OpenVMM or Image differs from the verified build.")
    manifest = json.loads((GUEST / "manifest.json").read_text())
    verify_inputs("blink", manifest["inputs"])
    if digest(INITRD) != manifest["initrd"]:
        raise SystemExit("Blink initramfs changed. Rebuild it.")
    target = digest(PRODUCT / ".evv/blink")
    if (PRODUCT / ".evv/SHA256SUMS").read_text().strip() != target + "  blink":
        raise SystemExit("Product checksum mismatch.")
    return target


def acquire():
    lock = LOCK.open("a+b")
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        lock.close()
        return None
    return lock


def running():
    lock = acquire()
    if lock is None:
        return True
    lock.close()
    return False


def healthy():
    try:
        with HTTP.open(URL + "/api/state", timeout=0.7) as resp:
            gpio = json.load(resp)["gpio"]
            return "17" in gpio["buttons"] and "18" in gpio["leds"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def logdir():
    return LOGS / CURRENT.read_text().strip()


def serve():
    lock = acquire()
    if lock is None:
        raise SystemExit("Another Blink guest is running.")
    with lock:
        expected = verify()
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", PORT))
        STOP.unlink(missing_ok=True)
        out = LOGS / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        out.mkdir(parents=True)
        CURRENT.write_text(out.name)
        print(out, flush=True)
        args = [str(VMM), "--hypervisor", "whp", "--hv", "-p", "1", "-m", "256M",
                "-k", str(IMAGE), "-r", str(INITRD), "--com1", "file=serial.log",
                "--net", f"consomme:hostfwd=tcp:127.0.0.1:{PORT}-:8791",
                "--guest-shutdown-action", "exit:0", "--guest-reset-action", "exit:3",
                "--guest-crash-action", "exit:4", "-c",
                "console=ttyAMA0,115200 loglevel=4 panic=-1 rdinit=/init -- evv-openvmm-blink"]
        serial = out / "serial.log"
        with (out / "host.log").open("wb") as host:
            started = time.monotonic()
            proc = subprocess.Popen(args, cwd=out, stdin=subprocess.PIPE, stdout=host,
                                    stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                while True:
                    if proc.poll() is not None or time.monotonic() - started > 30:
                        raise SystemExit(f"Guest failed to start. See {out}")
                    if STOP.exists():
                        return
                    if serial.exists():
                        content = serial.read_text(errors="replace")
                        if ("EVV guest verified /blink sha256=" + expected in content and
                                "Blink interval: 500 ms" in content and healthy()):
                            break
                    time.sleep(0.1)
                ready = f"{URL}/ ready in {time.monotonic()-started:.3f} s. VM PID {proc.pid}"
                (out / "ready.txt").write_text(ready)
                print(ready, flush=True)
                while not STOP.exists():
                    if proc.poll() is not None:
                        raise SystemExit(f"Guest exited unexpectedly. See {out}")
                    time.sleep(0.25)
            except KeyboardInterrupt:
                pass
            finally:
                if proc.poll() is None:
                    try:
                        proc.stdin.write(b"quit\n")
                        proc.stdin.flush()
                        proc.wait(timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        proc.kill()
                        proc.wait()
                proc.stdin.close()
                STOP.unlink(missing_ok=True)


def start():
    if not running():
        verify()
        with (GUEST / "launcher.log").open("ab") as log:
            child = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "run"],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(350):
                if child.poll() is not None:
                    raise SystemExit(f"Launch failed. See {log.name}")
                if running() and CURRENT.exists() and (logdir() / "ready.txt").exists() and healthy():
                    break
                time.sleep(0.1)
    status()


def status():
    if not running():
        raise SystemExit("Stopped")
    if not healthy():
        raise SystemExit(f"Guest not ready. See {logdir()}")
    print(f"Running {URL}/\nLogs: {logdir()}")


def stop():
    if running():
        STOP.touch()
        for _ in range(100):
            if not running():
                break
            time.sleep(0.1)
        else:
            raise SystemExit("Stop timeout. Check host.log.")
    print("Stopped")


def test():
    status()
    verify()
    env = dict(os.environ, PYTHONPATH=str(ROOT / "EmbeddedWorkbench"), NO_PROXY="127.0.0.1")
    result = subprocess.run([sys.executable, "-B", "simulate.py", "test"], cwd=PRODUCT,
                            env=env, capture_output=True)
    (logdir() / "product-test.log").write_bytes(result.stdout + result.stderr)
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    if result.returncode:
        raise SystemExit(result.returncode)
    verify()


if __name__ == "__main__":
    commands = {"start": start, "run": serve, "stop": stop, "status": status, "test": test}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=commands)
    commands[parser.parse_args().action]()
