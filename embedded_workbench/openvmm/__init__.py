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
    "blink-orangepi-zero2w": "EvvBlink-OrangePiZero2W",
    "blink-orangepi-zero3w": "EvvBlink-OrangePiZero3W",
    "blink-lyra-plus": "EvvBlink-LyraPlus",
    "servopet-imx91s": "EvvServoPet-IMX91S",
    "servopet-lyra": "EvvServoPet-Lyra",
    "myfriend-orangepi-zero2w": "EvvMyFriend-OrangePiZero2W",
    "myfriend-lyra-zero-w": "EvvMyFriend-LyraZeroW",
    "stream-tx": "EvvStreamTx-RPI5",
    "stream-rx": "EvvStreamRx-Lyra",
}
DESCRIPTIONS = {
    "blink": "Blink VM    http://127.0.0.1:8791/",
    "blink-orangepi-zero2w": "Blink VM (Orange Pi Zero 2W)    http://127.0.0.1:8802/",
    "blink-orangepi-zero3w": "Blink VM (Orange Pi Zero 3W)    http://127.0.0.1:8803/",
    "blink-lyra-plus": "Blink VM (Luckfox Lyra Plus, ARM64 sim build)    http://127.0.0.1:8812/",
    "servopet-imx91s": "ServoPet VM (i.MX91S)    http://127.0.0.1:8768/",
    "servopet-lyra": "ServoPet VM (Lyra, ARM64 sim build)    http://127.0.0.1:8767/",
    "myfriend-orangepi-zero2w": "MyFriend VM (Orange Pi Zero 2W)    http://127.0.0.1:8793/",
    "myfriend-lyra-zero-w": "MyFriend VM (Lyra Zero W, ARM64 sim build)    http://127.0.0.1:8794/",
}


def profile(settings):
    name = settings.get("profile")
    if name not in PRODUCTS:
        raise ValueError(f"Unknown OpenVMM profile: {name}")
    return name


def describe(settings):
    name = profile(settings)
    if name in DESCRIPTIONS:
        return DESCRIPTIONS[name]
    return ("Stream TX + RX (start/stop both VMs)    "
            "TX http://127.0.0.1:8796/    RX http://127.0.0.1:8797/")


@contextmanager
def build_lock(folder, group):
    """Do not replace the initramfs of a live session."""
    import msvcrt

    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ("stream.lock" if group == "stream" else "vm.lock")).open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError(f"OpenVMM {group} is busy. Stop the session before building.") from error
        yield


def build(home, group, profile_name=None):
    # The Windows Python package may be installed outside the workspace.
    wsl = ["wsl.exe", "-d", os.environ.get("EVV_WSL_DISTRO", "Debian"), "--exec"]
    builder = PACKAGE / f"build_{group}.py"
    folder_name = group if (profile_name is None or profile_name == group) else profile_name
    extra = [] if (profile_name is None or profile_name == group) else ["--profile", profile_name]
    with build_lock(home / folder_name, folder_name):
        path = subprocess.run([*wsl, "wslpath", "-u", str(builder)], cwd=home.parent,
                              capture_output=True)
        if path.returncode or not path.stdout.strip():
            # wsl.exe startup errors may be UTF-16LE on stdout, unlike wslpath.
            message = path.stderr or path.stdout
            encoding = "utf-16-le" if b"\x00" in message else "utf-8"
            detail = message.decode(encoding, errors="replace").strip()
            raise RuntimeError(f"Cannot access the OpenVMM builder in WSL ({wsl[2]}): {detail}")
        script = path.stdout.decode("utf-8").strip()
        return subprocess.run([*wsl, "python3", "-B", script, *extra], cwd=home).returncode


def manage(root, settings, operation, arguments):
    name = profile(settings)
    if root.name != PRODUCTS[name]:
        raise ValueError(f"The '{name}' OpenVMM profile requires a checkout named {PRODUCTS[name]}")
    group = name.split("-")[0]
    stream_test = group == "stream" and operation == "test"
    if arguments and not (stream_test and arguments == ["--interrupt"]):
        raise ValueError(f"Unsupported arguments for OpenVMM {name} {operation}: {arguments}")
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
        if group == "stream":
            return build(home, group)
        return build(home, group, profile_name=None if name == group else name)

    folder = home / ("stream" if group == "stream" else name)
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
    if stream_test:
        actions = arguments
    elif group == "stream" or name == group:
        actions = [operation]
    else:
        actions = ["--profile", name, operation]
    env = dict(os.environ, EVV_OPENVMM_HOME=str(home))
    return subprocess.run([sys.executable, "-B", str(PACKAGE / script), *actions],
                          cwd=root, env=env).returncode
