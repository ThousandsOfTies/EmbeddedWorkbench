"""Build the diskless Blink guest using Debian arm64. No Product build."""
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

INIT = Path(__file__).resolve().with_name("init_blink.py")
HERE = Path.cwd() / "blink"
ROOT = HERE.parents[1]
PRODUCT = ROOT / "EvvBlink-RPI5"
TOOLS = PRODUCT / "repos/tools"
GEN = Path(os.environ.get("GEN_INIT_CPIO", Path.home() / "build/wsl-gpio/usr/gen_init_cpio"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build():
    if platform.machine() != "aarch64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Build this initramfs in Debian 13 ARM64 with Python 3.13.")
    env = dict(os.environ, PYTHONPATH=str(ROOT / "EmbeddedWorkbench"))
    for action in ("verify", "validate"):
        subprocess.run([sys.executable, "-B", "build.py", action], cwd=PRODUCT,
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
            tracked[str(src.relative_to(ROOT))] = sha(src)

    add(INIT, "/init", True)
    tracked["@init"] = sha(INIT)
    add(PRODUCT / ".evv/blink", "/blink", True, True)
    add(PRODUCT / ".evv/SHA256SUMS", "/SHA256SUMS", track=True)
    add(PRODUCT / ".evv/gpio.csv", "/hardware/gpio.csv", track=True)
    runtime = TOOLS / "targets/linux-device/runtime/web-bridge"
    web = "/opt/evv/runtime/web-bridge"
    for script in ("bridge.py", "hardware_config.py", "metrics.py", "request_validation.py"):
        add(runtime / script, f"{web}/{script}", track=True)
    for name in ("index.html", "blink.mjs"):
        add(PRODUCT / "panel" / name, f"{web}/panel/{name}", track=True)
    add(TOOLS / "web-simulator/components/json-transport.mjs",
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
    # Only inspect the system interpreter, ip, and Debian's own extension modules.
    for dest, (src, _) in list(files.items()):
        if not (dest.startswith("/usr/bin/") or dest.endswith(".so")):
            continue
        deps = subprocess.check_output(["ldd", src], text=True)
        if "not found" in deps:
            raise RuntimeError(deps)
        for lib in re.findall(r"(/[\w.+/-]+)\s+\(0x", deps):
            add(lib, executable=True)

    dirs = {"/dev", "/proc", "/sys", "/run", "/tmp", "/etc"}
    for name in files:
        dirs.update(str(p) for p in Path(name).parents if str(p) != "/")
    listing = [f"dir {d} 0755 0 0" for d in sorted(dirs)]
    listing.append("nod /dev/console 0600 0 0 c 5 1")
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        for i, (name, (src, perm)) in enumerate(sorted(files.items())):
            link = tmp / str(i)
            link.symlink_to(src)
            listing.append(f"file {name} {link} {perm} 0 0")
        spec = tmp / "files"
        spec.write_text("\n".join(listing) + "\n")
        with (tmp / "root.cpio").open("wb") as archive:
            subprocess.run([GEN, "-t", "0", spec], stdout=archive, check=True)
        dest = HERE / "blink.cpio.gz"
        with (tmp / "root.cpio").open("rb") as source, gzip.GzipFile(
            str(dest.with_suffix(".tmp")), "wb", compresslevel=3, mtime=0
        ) as output:
            shutil.copyfileobj(source, output)
        dest.with_suffix(".tmp").replace(dest)
    info = {"inputs": tracked, "initrd": sha(dest)}
    (HERE / "manifest.json").write_text(json.dumps(info, indent=2) + "\n")
    print(f"{dest.name}: {dest.stat().st_size:,} bytes, {len(files)} files, {info['initrd']}")


if __name__ == "__main__":
    HERE.mkdir(exist_ok=True)
    build()
