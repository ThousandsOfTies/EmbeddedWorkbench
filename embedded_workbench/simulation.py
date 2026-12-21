"""Manage a local Product simulator without taking ownership of its hardware."""

from contextlib import contextmanager, suppress
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit


@contextmanager
def process(command, **kwargs):
    """Run a child in its own process group and reap it on normal exit or interruption."""
    child = subprocess.Popen(command, start_new_session=True, **kwargs)
    try:
        yield child
    finally:
        if child.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def until(test, timeout=12, children=()):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for child in children:
            if child.poll() is not None:
                raise RuntimeError(f"Simulator process exited ({child.returncode}): {child.args[0]}")
        if result := test():
            return result
        time.sleep(0.05)
    raise RuntimeError("Simulator readiness check timed out")


def endpoint(url):
    address = urlsplit(url)
    if address.scheme != "http" or address.hostname != "127.0.0.1" or address.port is None:
        raise ValueError("Simulator health_url must use http://127.0.0.1:<port>")
    return address


def healthy(url):
    address = endpoint(url)
    con = http.client.HTTPConnection(address.hostname, address.port, timeout=0.3)
    try:
        con.request("GET", address.path or "/")
        response = con.getresponse()
        if response.status != 200:
            return False
        if address.path == "/health" and "application/json" in response.getheader("Content-Type", ""):
            return json.loads(response.read(65536)).get("ok", True) is True
        return True
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        con.close()


def control(path, message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(1)
        try:
            peer.connect(str(path))
            peer.sendall(message)
            return peer.recv(32) == b"ok"
        except (FileNotFoundError, ConnectionRefusedError):
            return False


def session_directory(root):
    state = Path("/var/tmp") / f"evv-{os.getuid()}"
    state.mkdir(mode=0o700, exist_ok=True)
    info = state.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Simulator state directory must be owned by the current user and private: {state}")
    token = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return state, token


def show_logs(paths):
    """Print at most the last 100 lines (64 KiB) per log, including stopped sessions."""
    found = False
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - 65536))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
        # Redirected Windows terminals can use a legacy code page.
        output = "\n".join([f"==> {path} <==", *lines[-100:]])
        try:
            print(output)
        except UnicodeEncodeError as error:
            print(output.encode(error.encoding, "backslashreplace").decode(error.encoding))
        found = True
    if not found:
        raise ValueError("No simulator logs found. Start a session with 'evv sim start'.")
    return 0


def manage(root, action, command, url, *, env=None):
    if sys.platform != "linux":
        raise ValueError("Managed simulation requires Linux or WSL. Use sim run for foreground execution.")
    import fcntl
    if url:
        endpoint(url)
    state, token = session_directory(root)
    control_path = state / f"{token}.sock"
    log_path = state / f"{token}.log"
    if action == "logs":
        return show_logs([log_path])
    with (state / f"{token}.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        active = control(control_path, b"status")
        if action == "status":
            if not active:
                print("Simulator is stopped.")
                return 1
            if url and not healthy(url):
                print(f"Simulator health check failed. Log: {log_path}")
                return 1
            print(f"Running. {url or ''}".rstrip())
            return 0
        if action == "stop":
            if active:
                control(control_path, b"stop")
                until(lambda: not control_path.exists())
            print("Simulator is stopped.")
            return 0
        if active:
            if url and not healthy(url):
                raise ValueError(f"Simulator is running but unhealthy. Log: {log_path}")
            print(f"Simulator is already running. {url or ''}")
            return 0
        if url and healthy(url):
            raise ValueError(f"Another process is serving {url}")
        control_path.unlink(missing_ok=True)
        with log_path.open("wb") as log:
            worker = subprocess.Popen(
                [sys.executable, "-m", __name__, str(control_path), *command],
                cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, env=env,
            )
        try:
            until(lambda: control(control_path, b"status") and (not url or healthy(url)),
                  children=[worker])
        except (RuntimeError, OSError, KeyboardInterrupt) as error:
            if worker.poll() is None:
                worker.terminate()
                worker.wait(timeout=12)
            if isinstance(error, KeyboardInterrupt):
                raise
            raise ValueError(f"{error}. Log: {log_path}") from error
        print(f"Simulator started. {url or ''}\nLog: {log_path}")
        return 0


def supervise(path, command):
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        try:
            listener.listen()
            listener.settimeout(0.15)
            with process(command, stdin=subprocess.DEVNULL) as child:
                while not stopping and child.poll() is None:
                    try:
                        conn, _ = listener.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        conn.settimeout(0.5)
                        with suppress(OSError):
                            message = conn.recv(32)
                            if message in {b"status", b"stop"}:
                                conn.sendall(b"ok")
                                stopping = message == b"stop"
                return 0 if stopping else child.returncode or 0
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(supervise(Path(sys.argv[1]), sys.argv[2:]))
