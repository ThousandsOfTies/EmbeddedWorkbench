"""Build a diskless Blink guest using Debian arm64 and pure-stdlib vbus v1."""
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
    ew_pkg = root / "EmbeddedWorkbench/embedded_workbench"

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

    # Pure-stdlib v1 bus runtime
    for rel in ("__init__.py", "services.py"):
        add(ew_pkg / rel, f"/opt/evv/py/embedded_workbench/{rel}", track=True)
    for py_file in sorted((ew_pkg / "vbus").glob("*.py")):
        add(py_file, f"/opt/evv/py/embedded_workbench/vbus/{py_file.name}", track=True)

    for name in ("index.html", "blink.mjs"):
        add(product / "panel" / name, f"/opt/evv/panel/{name}", track=True)
    add(tools / "web-simulator/components/json-transport.mjs",
        "/opt/evv/components/json-transport.mjs", track=True)

    add("/usr/bin/python3.13", executable=True)
    add("/usr/bin/ip", executable=True)
    base = Path("/usr/lib/python3.13")
    if not base.is_dir():
        raise FileNotFoundError(base)
    for f in base.rglob("*"):
        if f.suffix in {".py", ".so"} and not {"test", "tests", "idlelib", "tkinter"}.intersection(f.parts):
            add(f)

    # Resolve shared libraries for interpreter, ip, stdlib extensions, and /blink (when dynamic).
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
        list_file = tmp / "initramfs.list"
        list_file.write_text("\n".join(listing) + "\n")
        raw = here / "initramfs.cpio"
        with raw.open("wb") as out:
            subprocess.run([str(GEN), "-t", "0", str(list_file)], stdout=out, check=True)
        dest = here / "blink.cpio.gz"
        tmp_gz = dest.with_suffix(".tmp")
        with raw.open("rb") as src, gzip.GzipFile(str(tmp_gz), "wb", compresslevel=3, mtime=0) as dst:
            shutil.copyfileobj(src, dst)
        tmp_gz.replace(dest)
        raw.unlink()
        stale = here / "initramfs.cpio.gz"
        if stale.exists():
            stale.unlink()

    manifest = {"profile": profile_name, "protocol": "v1", "initrd": sha(dest), "inputs": tracked}
    (here / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"{profile_name}/{dest.name}: {dest.stat().st_size:,} bytes, {len(all_files)} files, {manifest['initrd']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=sorted(BLINK_PROFILES), default="blink")
    args = parser.parse_args()
    build(args.profile)


if __name__ == "__main__":
    main()
