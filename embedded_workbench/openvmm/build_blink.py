"""Build a diskless Blink guest using Debian arm64."""
import argparse
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BLINK_PROFILES = {
    "blink": {
        "product": "EvvBlink-RPI5",
        "port": 8791,
        "evv_dir": ".evv",
        "use_env_chip": False,
    },
    "blink-orangepi-zero2w": {
        "product": "EvvBlink-OrangePiZero2W",
        "port": 8802,
        "evv_dir": ".evv",
        "use_env_chip": False,
    },
    "blink-orangepi-zero3w": {
        "product": "EvvBlink-OrangePiZero3W",
        "port": 8803,
        "evv_dir": ".evv",
        "use_env_chip": False,
    },
    "blink-lyra-plus": {
        "product": "EvvBlink-LyraPlus",
        "port": 8812,
        "evv_dir": ".evv/simulation",
        "use_env_chip": True,
    },
}

INIT = Path(__file__).resolve().with_name("init_blink.py")
GEN = Path(os.environ.get("GEN_INIT_CPIO", Path.home() / "build/wsl-gpio/usr/gen_init_cpio"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_blink_checksum(evv_dir):
    binary = evv_dir / "blink"
    if not binary.is_file():
        raise FileNotFoundError(f"Missing {binary}. Build the Product/simulation first.")
    expected = sha(binary) + "  blink"
    lines = (evv_dir / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    if expected not in lines:
        raise ValueError(f"SHA256SUMS mismatch for {binary}")


def build(profile_name):
    if platform.machine() != "aarch64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Build this initramfs in Debian 13 ARM64 with Python 3.13.")
    cfg = BLINK_PROFILES[profile_name]
    here = Path.cwd() / profile_name
    here.mkdir(parents=True, exist_ok=True)
    root = here.parents[1]
    product = root / cfg["product"]
    evv_dir = product / cfg["evv_dir"]
    tools = product / "repos/tools"

    env = dict(os.environ, PYTHONPATH=str(root / "EmbeddedWorkbench"))
    if cfg["use_env_chip"]:
        subprocess.run([sys.executable, "-B", "build.py", "validate"], cwd=product,
                       env=env, check=True)
        verify_blink_checksum(evv_dir)
    else:
        for action in ("verify", "validate"):
            subprocess.run([sys.executable, "-B", "build.py", action], cwd=product,
                           env=env, check=True)
    files = {}
    tracked = {}

    def add(src, dest=None, executable=False, track=False):
        src = Path(src)
        if not src.is_file():
            raise FileNotFoundError(src)
        dest = dest or str(src)
        files[dest] = (src, "0755" if executable else "0644")
        if track:
            tracked[str(src.relative_to(root))] = sha(src)

    add(INIT, "/init", True)
    tracked["@init"] = sha(INIT)
    add(evv_dir / "blink", "/blink", True, True)
    add(evv_dir / "SHA256SUMS", "/SHA256SUMS", track=True)
    add(evv_dir / "gpio.csv", "/hardware/gpio.csv", track=True)
    runtime = tools / "targets/linux-device/runtime/web-bridge"
    web = "/opt/evv/runtime/web-bridge"
    for script in ("bridge.py", "hardware_config.py", "metrics.py", "request_validation.py"):
        add(runtime / script, f"{web}/{script}", track=True)
    for name in ("index.html", "blink.mjs"):
        add(product / "panel" / name, f"{web}/panel/{name}", track=True)
    add(tools / "web-simulator/components/json-transport.mjs",
        f"{web}/gar-components/json-transport.mjs", track=True)

    add("/usr/bin/python3.13", executable=True)
    add("/usr/bin/ip", executable=True)
    modules = ("aiohttp aiohappyeyeballs aiosignal async_timeout attr attrs frozenlist "
               "idna multidict propcache yarl").split()
    paths = [Path("/usr/lib/python3.13")]
    paths.extend(Path("/usr/lib/python3/dist-packages") / name for name in modules)
    for base in paths:
        if not base.is_dir():
            raise FileNotFoundError(base)
        for f in base.rglob("*"):
            if f.suffix in {".py", ".so"} and not {"test", "tests", "idlelib", "tkinter"}.intersection(f.parts):
                add(f)

    # Resolve shared libraries for interpreter, ip, Debian extensions, and /blink (when dynamic).
    queue = [src for dest, (src, _) in files.items()
             if dest.startswith("/usr/bin/") or dest.endswith(".so") or dest == "/blink"]
    seen = set()
    while queue:
        src = queue.pop()
        if src in seen:
            continue
        seen.add(src)
        proc = subprocess.run(["ldd", src], text=True, capture_output=True)
        deps = (proc.stdout or "") + (proc.stderr or "")
        if "not a dynamic executable" in deps:
            continue
        if proc.returncode or "not found" in deps:
            raise RuntimeError(f"{src}: {deps}")
        for lib in re.findall(r"(/[\w.+/-]+)\s+\(0x", proc.stdout or ""):
            lib_path = Path(lib)
            if lib not in files:
                add(lib_path, executable=True)
                queue.append(lib_path)

    guest_cfg = json.dumps({
        "profile": profile_name,
        "port": cfg["port"],
        "use_env_chip": cfg["use_env_chip"],
    }, indent=2) + "\n"

    dirs = {"/dev", "/proc", "/sys", "/run", "/tmp", "/etc"}
    for name in (*files, "/hardware/guest.json"):
        dirs.update(str(p) for p in Path(name).parents if str(p) != "/")
    listing = [f"dir {d} 0755 0 0" for d in sorted(dirs)]
    listing.append("nod /dev/console 0600 0 0 c 5 1")
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        guest_file = tmp / "guest.json"
        guest_file.write_text(guest_cfg)
        all_files = dict(files)
        all_files["/hardware/guest.json"] = (guest_file, "0644")
        for i, (name, (src, perm)) in enumerate(sorted(all_files.items())):
            link = tmp / str(i)
            link.symlink_to(src)
            listing.append(f"file {name} {link} {perm} 0 0")
        spec = tmp / "files"
        spec.write_text("\n".join(listing) + "\n")
        with (tmp / "root.cpio").open("wb") as archive:
            subprocess.run([GEN, "-t", "0", spec], stdout=archive, check=True)
        dest = here / "blink.cpio.gz"
        with (tmp / "root.cpio").open("rb") as source, gzip.GzipFile(
            str(dest.with_suffix(".tmp")), "wb", compresslevel=3, mtime=0
        ) as output:
            shutil.copyfileobj(source, output)
        dest.with_suffix(".tmp").replace(dest)
    info = {"inputs": tracked, "initrd": sha(dest), "profile": profile_name}
    (here / "manifest.json").write_text(json.dumps(info, indent=2) + "\n")
    print(f"{profile_name}/{dest.name}: {dest.stat().st_size:,} bytes, {len(all_files)} files, {info['initrd']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=tuple(BLINK_PROFILES), default="blink")
    build(parser.parse_args().profile)
