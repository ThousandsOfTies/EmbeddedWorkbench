"""Optional Windows ARM64 backend for the Product simulator commands."""

from contextlib import contextmanager
import os
from pathlib import Path
import platform
import subprocess
import sys


PACKAGE = Path(__file__).resolve().parent
PRODUCTS = {
    "blink": "EvvBlink-RPI5",
    "stream-tx": "EvvStreamTx-RPI5",
    "stream-rx": "EvvStreamRx-Lyra",
}


def profile(settings):
    name = settings.get("profile")
    if name not in PRODUCTS:
        raise ValueError(f"Unknown OpenVMM profile: {name}")
    return name


def describe(settings):
    if profile(settings) == "blink":
        return "Blink VM    http://127.0.0.1:8791/"
    return ("Stream TX + RX (start/stop both VMs)    "
            "TX http://127.0.0.1:8796/    RX http://127.0.0.1:8797/")


@contextmanager
def build_lock(folder, group):
    """Do not replace the initramfs of a live session."""
    import msvcrt

    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ("vm.lock" if group == "blink" else "stream.lock")).open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError(f"OpenVMM {group} is busy. Stop the session before building.") from error
        yield


def build(home, group):
    # The Windows Python package may be installed outside the workspace.
    wsl = ["wsl.exe", "-d", os.environ.get("EVV_WSL_DISTRO", "Debian"), "--exec"]
    builder = PACKAGE / f"build_{group}.py"
    with build_lock(home / group, group):
        path = subprocess.run([*wsl, "wslpath", "-u", str(builder)], cwd=home.parent,
                              capture_output=True)
        if path.returncode or not path.stdout.strip():
            # wsl.exe startup errors may be UTF-16LE on stdout, unlike wslpath.
            message = path.stderr or path.stdout
            encoding = "utf-16-le" if b"\x00" in message else "utf-8"
            detail = message.decode(encoding, errors="replace").strip()
            raise RuntimeError(f"Cannot access the OpenVMM builder in WSL ({wsl[2]}): {detail}")
        script = path.stdout.decode("utf-8").strip()
        return subprocess.run([*wsl, "python3", "-B", script], cwd=home).returncode


def manage(root, settings, operation, arguments):
    name = profile(settings)
    if root.name != PRODUCTS[name]:
        raise ValueError(f"The '{name}' OpenVMM profile requires a checkout named {PRODUCTS[name]}")
    group = name.split("-")[0]
    stream_test = group == "stream" and operation == "test"
    if arguments and not (stream_test and arguments == ["--interrupt"]):
        raise ValueError(f"Unsupported arguments for OpenVMM {group} {operation}: {arguments}")
    if sys.platform != "win32" or platform.machine().lower() not in {"arm64", "aarch64"}:
        raise ValueError("Run OpenVMM from Windows ARM64 Python in PowerShell. "
                         "Use --simulator local for the Product's original simulator.")
    home = Path(os.environ.get("EVV_OPENVMM_HOME", root.parent / "openvmm-test")).resolve()
    if home.parent != root.parent or home == root:
        raise ValueError("EVV_OPENVMM_HOME must be a separate directory next to the Product")
    if group == "stream":
        print("OpenVMM: EvvStreamTx-RPI5 + EvvStreamRx-Lyra (shared session)", flush=True)
    if operation in {"build", "run", "start"} and group == "stream":
        for role in ("stream-tx", "stream-rx"):
            peer = root.parent / PRODUCTS[role]
            if not (peer / "product.json").is_file():
                raise ValueError(f"Stream requires both Product checkouts. Missing {peer}")
    if operation == "build":
        return build(home, group)

    folder = home / group
    if operation == "logs":
        from ..simulation import show_logs

        paths = [folder / "launcher.log"]
        marker = folder / "current.txt"
        if marker.is_file():
            session = marker.read_text().strip()
            directory = (folder / "logs" / session).resolve()
            if not session or directory.parent != (folder / "logs").resolve():
                raise ValueError("Invalid OpenVMM session directory")
            paths.extend(sorted(directory.glob("*.log")))
        return show_logs(paths)
    if operation in {"run", "start"}:
        for path in (home / "openvmm.exe", home.parent / "wsl-kernel/Image", folder / "manifest.json"):
            if not path.is_file():
                raise ValueError(f"Missing {path}. See docs/openvmm.md for setup.")
    if not folder.is_dir():
        print("Stopped")
        return 0 if operation == "stop" else 1

    script = "verify_stream.py" if stream_test else f"{group}.py"
    actions = arguments if stream_test else [operation]
    env = dict(os.environ, EVV_OPENVMM_HOME=str(home))
    return subprocess.run([sys.executable, "-B", str(PACKAGE / script), *actions],
                          cwd=root, env=env).returncode
