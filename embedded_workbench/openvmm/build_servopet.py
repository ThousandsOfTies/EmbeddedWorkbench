"""Build a diskless ServoPet guest using Debian arm64."""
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

SERVOPET_PROFILES = {
    "servopet-imx91s": {
        "product": "EvvServoPet-IMX91S",
        "port": 8768,
    },
    "servopet-lyra": {
        "product": "EvvServoPet-Lyra",
        "port": 8767,
    },
}

INIT = Path(__file__).resolve().with_name("init_servopet.py")
GEN = Path(os.environ.get("GEN_INIT_CPIO", Path.home() / "build/wsl-gpio/usr/gen_init_cpio"))
SKIP_PARTS = {".git", "__pycache__", "node_modules"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(profile_name):
    if platform.machine() != "aarch64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Build this initramfs in Debian 13 ARM64 with Python 3.13.")
    cfg = SERVOPET_PROFILES[profile_name]
    here = Path.cwd() / profile_name
    here.mkdir(parents=True, exist_ok=True)
    root = here.parents[1]
    product = root / cfg["product"]
    sim_out = product / "artifacts/evv/simulation"
    for req in ("gar-servoctl", "i2c-stub"):
        if not (sim_out / req).is_file():
            raise FileNotFoundError(f"Missing {sim_out / req}. Run evv sim build in WSL first.")

    files = {}
    tracked = {}
    prod_dest = "/opt/evv/product"

    def add(src, dest=None, executable=False, track=False):
        src = Path(src)
        if not src.is_file():
            raise FileNotFoundError(src)
        dest = dest or str(src)
        files[dest] = (src, "0755" if executable else "0644")
        if track:
            tracked[str(src.relative_to(root))] = sha(src)

    def add_tree(src_dir, dest_dir, track=False):
        if not src_dir.is_dir():
            return
        for f in sorted(src_dir.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src_dir)
            if SKIP_PARTS.intersection(rel.parts) or f.suffix in {".pyc", ".pyo"}:
                continue
            add(f, f"{dest_dir}/{rel.as_posix()}", executable=os.access(f, os.X_OK), track=track)

    add(INIT, "/init", True)
    tracked["@init"] = sha(INIT)
    add(sim_out / "gar-servoctl", "/opt/evv/bin/gar-servoctl", True, True)
    add(sim_out / "i2c-stub", "/opt/evv/bin/i2c-stub", True, True)

    add(product / "product.json", f"{prod_dest}/product.json", track=True)
    add_tree(product / "hardware", f"{prod_dest}/hardware", track=True)
    add_tree(product / "repos/app/simulation", f"{prod_dest}/repos/app/simulation", track=True)
    add_tree(product / "repos/tools/targets/linux-device/runtime/web-bridge",
             f"{prod_dest}/repos/tools/targets/linux-device/runtime/web-bridge", track=True)
    add_tree(product / "repos/tools/targets/linux-device/runtime/hardware-csv",
             f"{prod_dest}/repos/tools/targets/linux-device/runtime/hardware-csv", track=True)
    add_tree(product / "repos/tools/web-simulator/components",
             f"{prod_dest}/repos/tools/web-simulator/components", track=True)

    cuse_ko = subprocess.check_output(["modinfo", "-n", "cuse"], text=True).strip()
    add(cuse_ko, "/cuse.ko", executable=False)

    for tool in ("/usr/bin/python3.13", "/usr/bin/ip", "/usr/bin/kmod"):
        add(tool, executable=True)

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

    # Resolve shared libraries recursively for system tools, extensions, and native binaries.
    queue = [src for dest, (src, _) in files.items()
             if dest.startswith("/usr/bin/") or dest.startswith("/opt/evv/bin/") or dest.endswith(".so")]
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
        "build_id": sha(sim_out / "gar-servoctl"),
    }, indent=2) + "\n"

    dirs = {"/dev", "/proc", "/sys", "/run", "/run/gar", "/run/gar/metrics", "/tmp", "/etc"}
    for name in (*files, "/hardware/guest.json", "/etc/hosts", "/etc/nsswitch.conf"):
        dirs.update(str(p) for p in Path(name).parents if str(p) != "/")
    listing = [f"dir {d} 0755 0 0" for d in sorted(dirs)]
    listing.append("nod /dev/console 0600 0 0 c 5 1")
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        generated = {
            "/hardware/guest.json": guest_cfg,
            "/etc/hosts": "127.0.0.1 localhost\n",
            "/etc/nsswitch.conf": "hosts: files\n",
        }
        all_files = dict(files)
        for idx, (dest, content) in enumerate(generated.items()):
            f = tmp / f"gen_{idx}"
            f.write_text(content)
            all_files[dest] = (f, "0644")
        for i, (name, (src, perm)) in enumerate(sorted(all_files.items())):
            link = tmp / str(i)
            link.symlink_to(src)
            listing.append(f"file {name} {link} {perm} 0 0")
        spec = tmp / "files"
        spec.write_text("\n".join(listing) + "\n")
        with (tmp / "root.cpio").open("wb") as archive:
            subprocess.run([GEN, "-t", "0", spec], stdout=archive, check=True)
        dest = here / "servopet.cpio.gz"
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
    parser.add_argument("--profile", choices=tuple(SERVOPET_PROFILES), required=True)
    build(parser.parse_args().profile)
