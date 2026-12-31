"""Build both diskless Stream guests from local Products using pure-stdlib vbus v1."""
import gzip
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

INIT = Path(__file__).resolve().with_name("init_stream.py")
BASE = Path.cwd() / "stream"
ROOT = BASE.parents[1]
RX = ROOT / "EvvStreamRx-Lyra"
TX = ROOT / "EvvStreamTx-RPI5"
EW_PKG = ROOT / "EmbeddedWorkbench/embedded_workbench"
CUSE_SRC = EW_PKG / "vbus/cuse"
RUNTIME = "repos/tools/targets/linux-device/runtime"
BIN = BASE / "bin"
GEN = Path(os.environ.get("GEN_INIT_CPIO", Path.home() / "build/wsl-gpio/usr/gen_init_cpio"))
LIB = Path("/usr/lib/aarch64-linux-gnu")
PKG = Path("/usr/lib/python3/dist-packages")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def native():
    with (BIN / "rx-build.log").open("w") as out:
        subprocess.run(["bash", "scripts/build-native-rx.sh", BIN / "gar-stream-rx"],
                       cwd=RX, env=dict(os.environ, EVV_RX_LOCAL_BUILD="1"),
                       stdout=out, stderr=subprocess.STDOUT, check=True)
    subprocess.run(
        ["make", "-C", str(CUSE_SRC), f"BIN_DIR={BIN}", str(BIN / "evv-cuse-spi")],
        check=True,
    )
    env = subprocess.check_output([sys.executable, "-B", "tools/product.py", "environment",
                                   "--environment", "simulation", "--format", "json"], cwd=TX)
    (BIN / "tx.json").write_bytes(env)


def archive(files, out, primary=False):
    dirs = set()
    if primary:
        dirs.update(("/dev", "/proc", "/sys", "/run", "/run/evv", "/tmp", "/etc", "/run/gar/metrics"))
    for name in files:
        dirs.update(str(p) for p in Path(name).parents if str(p) != "/")
    entries = [f"dir {p} 0755 0 0" for p in sorted(dirs)]
    if primary:
        entries.append("nod /dev/console 0600 0 0 c 5 1")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for i, (name, src) in enumerate(files.items()):
            if not src.is_file():
                raise FileNotFoundError(src)
            link = tmp / str(i)
            link.symlink_to(src.absolute())
            entries.append(f"file {name} {link} 0755 0 0")
        spec = tmp / "cpio.txt"
        spec.write_text("\n".join(entries) + "\n")
        with (tmp / "part").open("wb") as f:
            subprocess.run([GEN, "-t", "0", spec], stdout=f, check=True)
        with (tmp / "part").open("rb") as f, gzip.GzipFile(fileobj=out, mode="wb", compresslevel=2, mtime=0) as g:
            shutil.copyfileobj(f, g)
    out.write(b"\0" * (-out.tell() % 4))


def common():
    files = {}

    def add(f, dest=None):
        files[dest or str(f)] = Path(f)

    for name in ("python3.13", "ip", "kmod", "awk", "dirname"):
        add("/usr/bin/" + name)
    add("/bin/sh")
    add(BIN / "evv-cuse-spi", "/usr/bin/evv-cuse-spi")
    # Also resolve libgstapp and libstdc++ for the native receiver.
    add(BIN / "gar-stream-rx", "/deps-rx")
    for name in ("cuse", "tun"):
        add(subprocess.check_output(["modinfo", "-n", name], text=True).strip(), "/" + name + ".ko")

    # Keep only gi (for GStreamer camera_tx.py); pure-stdlib v1 panel.
    for d in [Path("/usr/lib/python3.13"), PKG / "gi"]:
        if not d.is_dir():
            raise FileNotFoundError(d)
        for f in d.rglob("*"):
            if f.suffix in (".so", ".py") and not {"test", "tests", "tkinter", "idlelib"}.intersection(f.parts):
                add(f)

    # Pure-stdlib v1 bus runtime
    for rel in ("__init__.py", "services.py"):
        add(EW_PKG / rel, f"/opt/evv/py/embedded_workbench/{rel}")
    for py_file in sorted((EW_PKG / "vbus").glob("*.py")):
        add(py_file, f"/opt/evv/py/embedded_workbench/vbus/{py_file.name}")

    add(next(PKG.glob("spidev.*.so")))
    default = PKG / "periphery"
    if not default.is_dir():
        default = Path.home() / ".venvs/evv-migration/lib/python3.13/site-packages/periphery"
    periphery = Path(os.environ.get("EVV_PERIPHERY", default))
    if not (periphery / "__init__.py").is_file():
        raise SystemExit(f"Missing python-periphery at {periphery}. Set EVV_PERIPHERY in WSL.")
    for f in periphery.glob("*.py"):
        add(f, str(PKG / "periphery" / f.name))
    for f in (LIB / "girepository-1.0").glob("*.typelib"):
        add(f)
    for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
        add("/usr/share/fonts/truetype/dejavu/" + name)
    plug = "coreelements videotestsrc videoconvertscale videorate videofilter jpeg rtp rtpmanager udp pango app"
    for name in plug.split():
        add(LIB / "gstreamer-1.0" / f"libgst{name}.so")
    add(LIB / "gstreamer1.0/gstreamer-1.0/gst-plugin-scanner")
    for f in ("libgirepository-1.0.so.1", "libgirepository-2.0.so.0", "libgio-2.0.so.0"):
        add(LIB / f, "/lib/aarch64-linux-gnu/" + f)
    for name, f in list(files.items()):
        if name.startswith("/usr/bin/") or name in ("/bin/sh", "/deps-rx") or ".so" in f.name or name.endswith("gst-plugin-scanner"):
            deps = subprocess.check_output(["ldd", f], text=True)
            if "not found" in deps:
                raise RuntimeError(deps)
            for d in re.findall(r"(/[\w.+/-]+)\s+\(0x", deps):
                add(d)
    del files["/deps-rx"]
    with (BIN / "base.gz").open("wb") as f:
        archive(files, f, True)
    print("base", len(files), (BIN / "base.gz").stat().st_size)


def product(role, root):
    files = {"/init": INIT}
    rt = root / RUNTIME
    for src in (root / "repos/tools/web-simulator/components").glob("*"):
        if src.is_file():
            files[f"/opt/evv/components/{src.name}"] = src
    for src in (root / "panel").glob("*"):
        if src.is_file():
            files[f"/opt/evv/panel/{src.name}"] = src
    hw = root / (".gar/hardware/simulation" if role == "tx" else "hardware")
    for name in ("spi.csv", "gpio.csv"):
        files["/hardware/" + name] = hw / name
    if role == "tx":
        files["/app/environment.json"] = BIN / "tx.json"
        files["/app/gar_gpio_debounce.py"] = rt / "gpio-input/python/gar_gpio_debounce.py"
        for src in (root / "repos/app").glob("*.py"):
            files["/app/" + src.name] = src
    else:
        files["/app/gar-stream-rx"] = BIN / "gar-stream-rx"
        files["/hardware/environment.csv"] = hw / "environment.csv"
        for name in ("hardware-env.awk", "hardware-run.sh"):
            files["/app/" + name] = rt / "hardware-csv" / name
    image = BASE / f"{role}.cpio.gz"
    with image.with_suffix(".tmp").open("wb") as out, (BIN / "base.gz").open("rb") as base:
        shutil.copyfileobj(base, out)
        archive(files, out)
    image.with_suffix(".tmp").replace(image)
    print(role, image.stat().st_size, sha(image))
    return {
        "sha256": sha(image),
        "protocol": "v1",
        "files": {("@init" if f == INIT else str(f.relative_to(ROOT))): sha(f) for f in files.values()},
    }


if __name__ == "__main__":
    if platform.machine() != "aarch64" or sys.version_info[:2] != (3, 13):
        raise SystemExit("Build the Stream images in Debian 13 ARM64 with Python 3.13.")
    BIN.mkdir(parents=True, exist_ok=True)
    native()
    common()
    result = {k: product(k, p) for k, p in (("rx", RX), ("tx", TX))}
    (BASE / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
