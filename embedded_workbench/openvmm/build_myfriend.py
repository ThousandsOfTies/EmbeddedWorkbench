"""Build a diskless MyFriend guest using Debian arm64 and pure-stdlib vbus v1."""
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

MYFRIEND_PROFILES = {
    "myfriend-orangepi-zero2w": {
        "product": "EvvMyFriend-OrangePiZero2W",
        "port": 8793,
        "has_body": True,
    },
    "myfriend-lyra-zero-w": {
        "product": "EvvMyFriend-LyraZeroW",
        "port": 8794,
        "has_body": False,
    },
}

INIT = Path(__file__).resolve().with_name("init_myfriend.py")
GEN = Path(os.environ.get("GEN_INIT_CPIO", Path.home() / "build/wsl-gpio/usr/gen_init_cpio"))
SKIP_PARTS = {".git", "__pycache__", "node_modules"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(profile_name):
    if platform.machine() != "aarch64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Build this initramfs in Debian 13 ARM64 with Python 3.13.")
    cfg = MYFRIEND_PROFILES[profile_name]
    has_body = cfg["has_body"]
    here = Path.cwd() / profile_name
    here.mkdir(parents=True, exist_ok=True)
    root = here.parents[1]
    product = root / cfg["product"]
    sim_out = product / "artifacts/evv/simulation"
    ew_pkg = root / "EmbeddedWorkbench/embedded_workbench"
    cuse_src = ew_pkg / "vbus/cuse"
    bin_dir = here / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    prod_dest = "/opt/evv/product"

    cuse_targets = ["evv-cuse-spi"] + (["evv-cuse-i2c"] if has_body else [])
    subprocess.run(
        ["make", "-C", str(cuse_src), f"BIN_DIR={bin_dir}", *(str(bin_dir / t) for t in cuse_targets)],
        check=True,
    )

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
    add(product / "product.json", f"{prod_dest}/product.json", track=True)
    add_tree(product / ".gar/hardware/simulation", f"{prod_dest}/.gar/hardware/simulation", track=True)
    add_tree(product / "simulation", f"{prod_dest}/simulation", track=True)
    add_tree(product / "repos/app/application", f"{prod_dest}/repos/app/application", track=True)
    add_tree(product / "repos/app/shared", f"{prod_dest}/repos/app/shared", track=True)
    add_tree(product / "repos/app/firmware", f"{prod_dest}/repos/app/firmware", track=True)
    add_tree(product / "repos/tools/targets/linux-device/runtime/hardware-csv",
             f"{prod_dest}/repos/tools/targets/linux-device/runtime/hardware-csv", track=True)
    add_tree(product / "repos/tools/web-simulator/components",
             f"{prod_dest}/repos/tools/web-simulator/components", track=True)

    # Pure-stdlib v1 bus runtime
    for rel in ("__init__.py", "services.py"):
        add(ew_pkg / rel, f"/opt/evv/py/embedded_workbench/{rel}", track=True)
    for py_file in sorted((ew_pkg / "vbus").glob("*.py")):
        add(py_file, f"/opt/evv/py/embedded_workbench/vbus/{py_file.name}", track=True)

    native_bins = []
    for name in cuse_targets:
        cuse_bin = bin_dir / name
        add(cuse_bin, f"/opt/evv/bin/{name}", True, False)
        native_bins.append(cuse_bin)

    if has_body:
        add_tree(product / "hardware/orangepi-zero2w", f"{prod_dest}/hardware/orangepi-zero2w", track=True)
        bundle = product / "artifacts/from-codespace/files/app"
        if not (bundle / "build/composed-arm64/device-output").is_file():
            raise FileNotFoundError(f"Missing ARM64 bundle under {bundle}")
        add_tree(bundle, f"{prod_dest}/artifacts/from-codespace/files/app", track=True)
        for name in ("device-output", "gar_rotary_input", "gar-servoctl"):
            native_bins.append(bundle / "build/composed-arm64" / name)
        build_id = sha(bundle / "build/composed-arm64/device-output")
    else:
        for req in ("device-output", "gar_rotary_input"):
            src = sim_out / req
            if not src.is_file():
                raise FileNotFoundError(f"Missing {src}. Run evv sim build in WSL first.")
            add(src, f"/opt/evv/bin/{req}", True, True)
            native_bins.append(src)
        add_tree(product / "hardware", f"{prod_dest}/hardware", track=True)
        add_tree(product / "simulator", f"{prod_dest}/simulator", track=True)
        add(product / "scripts/run-face.cjs", f"{prod_dest}/scripts/run-face.cjs", track=True)
        build_id = sha(sim_out / "device-output")

    cuse_ko = subprocess.check_output(["modinfo", "-n", "cuse"], text=True).strip()
    add(cuse_ko, "/cuse.ko", executable=False)

    node_bin = shutil.which("node") or "/usr/bin/node"
    for tool in ("/usr/bin/python3.13", "/usr/bin/ip", "/usr/bin/kmod", "/bin/sh", node_bin):
        add(tool, "/usr/bin/node" if tool == node_bin else tool, executable=True)

    # Debian's libnode externalizes these builtins under /usr/share/nodejs.
    for builtin in (
        "/usr/share/nodejs/acorn/dist/acorn.js",
        "/usr/share/nodejs/acorn-walk/dist/walk.js",
        "/usr/share/nodejs/cjs-module-lexer/lexer.js",
        "/usr/share/nodejs/cjs-module-lexer/dist/lexer.js",
        "/usr/share/nodejs/minimatch/dist/cjs/index.bundle.js",
        "/usr/share/nodejs/undici/undici-fetch.js",
    ):
        if Path(builtin).is_file():
            add(builtin)

    base = Path("/usr/lib/python3.13")
    if not base.is_dir():
        raise FileNotFoundError(base)
    for f in base.rglob("*"):
        if f.suffix in {".py", ".so"} and not {"test", "tests", "idlelib", "tkinter"}.intersection(f.parts):
            add(f)

    # Resolve shared libraries recursively for node, python, tools, stubs, and native binaries.
    queue = [src for dest, (src, _) in files.items()
             if dest.startswith("/usr/bin/") or dest in ("/bin/sh",)
             or dest.startswith("/opt/evv/bin/") or dest.endswith(".so")]
    queue.extend(native_bins)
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
        "has_body": has_body,
        "build_id": build_id,
    }, indent=2) + "\n"

    dirs = {"/dev", "/proc", "/sys", "/run", "/run/evv", "/run/gar", "/run/gar/metrics",
            "/run/gar/hardware", "/run/gar/effects", "/tmp", "/etc"}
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
        dest = here / "myfriend.cpio.gz"
        with (tmp / "root.cpio").open("rb") as source, gzip.GzipFile(
            str(dest.with_suffix(".tmp")), "wb", compresslevel=3, mtime=0
        ) as output:
            shutil.copyfileobj(source, output)
        dest.with_suffix(".tmp").replace(dest)
    info = {"inputs": tracked, "initrd": sha(dest), "profile": profile_name, "protocol": "v1"}
    (here / "manifest.json").write_text(json.dumps(info, indent=2) + "\n")
    print(f"{profile_name}/{dest.name}: {dest.stat().st_size:,} bytes, {len(all_files)} files, {info['initrd']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=tuple(MYFRIEND_PROFILES), required=True)
    build(parser.parse_args().profile)
