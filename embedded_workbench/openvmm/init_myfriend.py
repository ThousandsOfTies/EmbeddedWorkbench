#!/usr/bin/python3.13 -IBuS
"""PID 1 for the RAM-only MyFriend guest using v1 bus-scoped TCP (embedded_workbench.vbus)."""
import os
import sys

if os.getpid() != 1 or sys.argv[1:] != ["evv-openvmm-myfriend"]:
    sys.exit("Only for the EvvMyFriend OpenVMM initramfs")

import asyncio
import csv
import ctypes
import hashlib
import json
import subprocess
import time
import traceback
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

libc = ctypes.CDLL(None, use_errno=True)
PY_ROOT = "/opt/evv/py"
PROD = Path("/opt/evv/product")
BIN = Path("/opt/evv/bin")
SERVICES_PATH = Path("/run/evv/services.json")
GUEST_IP = "10.0.0.2"
HTTP = build_opener(ProxyHandler({}))


def mount(kind, target):
    if libc.mount(kind.encode(), target.encode(), kind.encode(), 0, None):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def wait_for(fn, label, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        obj = fn()
        if obj:
            return obj
        time.sleep(0.025)
    raise TimeoutError(label)


def checked_cuse(node):
    if not node.is_char_device():
        return False
    dev = node.stat().st_rdev
    sysfs = Path(f"/sys/dev/char/{os.major(dev)}:{os.minor(dev)}")
    return sysfs.resolve().parent.name == "cuse"


def http_ok(url):
    try:
        with HTTP.open(url, timeout=0.5) as resp:
            return resp.status == 200
    except OSError:
        return False


def read_rows(path):
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream))


async def read_endpoint_async(path, label, tasks, limit=400):
    for _ in range(limit):
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text.startswith("tcp://"):
                return text
        for t in tasks:
            if t.done():
                raise RuntimeError(f"{t.get_name()} exited early: {t.result()}")
        await asyncio.sleep(0.05)
    raise TimeoutError(label)


async def tcp_relay(listen_host, listen_port, target_host, target_port):
    async def pipe(reader, writer):
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            try:
                writer.close()
            except OSError:
                pass

    async def handle(client_reader, client_writer):
        try:
            upstream_reader, upstream_writer = await asyncio.open_connection(target_host, target_port)
        except OSError:
            client_writer.close()
            return
        await asyncio.gather(
            pipe(client_reader, upstream_writer),
            pipe(upstream_reader, client_writer),
        )

    server = await asyncio.start_server(handle, listen_host, listen_port)
    print(f"EVV relay {listen_host}:{listen_port} -> {target_host}:{target_port}")
    async with server:
        await server.serve_forever()


def run():
    for fs, dest in (("devtmpfs", "/dev"), ("proc", "/proc"), ("sysfs", "/sys"),
                     ("configfs", "/sys/kernel/config")):
        mount(fs, dest)
    print("EVV kernel", os.uname().release, os.uname().machine,
          "boot_id", Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    cfg = json.loads(Path("/hardware/guest.json").read_text())
    port = int(cfg["port"])
    has_body = bool(cfg["has_body"])

    if has_body:
        bin_dir = PROD / "artifacts/from-codespace/files/app/build/composed-arm64"
        run_face = PROD / "artifacts/from-codespace/files/app/scripts/run-face.cjs"
    else:
        bin_dir = BIN
        run_face = PROD / "scripts/run-face.cjs"
    build_id = hashlib.sha256((bin_dir / "device-output").read_bytes()).hexdigest()
    print(f"EVV guest verified device-output sha256={build_id}")

    sys.path.insert(0, PY_ROOT)
    from embedded_workbench.services import Services
    from embedded_workbench.vbus import (
        GpioBridgeClient,
        GpioBusAdapter,
        LinuxGpioSimBackend,
        VBusPanelServer,
        VirtualPca9685,
        VirtualSpiLcd,
        connect_service,
        parse_gpio_csv,
    )

    subprocess.run(["insmod", "/cuse.ko"], executable="/usr/bin/kmod", check=True)
    wait_for(Path("/dev/cuse").is_char_device, "/dev/cuse")

    def ip(*args):
        subprocess.run(["/usr/bin/ip", *args], check=True)
    nic = wait_for(lambda: next((p.name for p in Path("/sys/class/net").iterdir()
                                 if p.name != "lo"), None), "no virtual NIC")
    ip("link", "set", "lo", "up")
    ip("addr", "add", f"{GUEST_IP}/24", "dev", nic)
    ip("link", "set", nic, "up")
    ip("-color=never", "-br", "addr")

    hw_src = PROD / ".gar/hardware/simulation"
    hw_dir = Path("/run/gar/hardware")
    hw_dir.mkdir(parents=True, exist_ok=True)
    Path("/run/evv").mkdir(parents=True, exist_ok=True)
    Path("/run/gar/metrics").mkdir(parents=True, exist_ok=True)
    gpio_rows = read_rows(hw_src / "gpio.csv")
    sysfs_root = None
    if gpio_rows:
        sim = Path("/sys/kernel/config/gpio-sim/evv-myfriend")
        bank = sim / "gpio-bank0"
        sim.mkdir()
        bank.mkdir()
        (bank / "num_lines").write_text(f"{1 + max(int(r['line']) for r in gpio_rows)}\n")
        (bank / "label").write_text("evv-sim\n")
        (sim / "live").write_text("1\n")
        chip = Path("/dev") / (bank / "chip_name").read_text().strip()
        wait_for(chip.is_char_device, str(chip))
        sysfs_root = next(Path("/sys/devices/platform").glob("gpio-sim.*/gpiochip*"))
        for r in gpio_rows:
            r["chip"] = str(chip)
        with (hw_dir / "gpio.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(gpio_rows[0].keys()))
            writer.writeheader()
            writer.writerows(gpio_rows)
        print(f"EVV gpio-sim {chip} ready")
    for table in ("spi.csv", "i2c.csv"):
        src = hw_src / table
        if src.is_file():
            (hw_dir / table).write_bytes(src.read_bytes())

    spi_rows = read_rows(hw_dir / "spi.csv")
    i2c_rows = read_rows(hw_dir / "i2c.csv")
    dc_line = next((r["line"] for r in gpio_rows if r["name"] in {"lcd_dc", "display_dc"}), None)

    env = dict(
        os.environ,
        PATH="/usr/bin:/bin",
        HOME="/tmp",
        LANG="C.UTF-8",
        PYTHONDONTWRITEBYTECODE="1",
        GAR_RUNTIME_DIR="/run/gar",
        GAR_HARDWARE_DIR=str(hw_dir),
        GAR_METRICS_DIR="/run/gar/metrics",
        EVV_SERVICES=str(SERVICES_PATH),
    )

    async def serve():
        tasks = []
        service_map = {}

        async def wait_task(check, label, limit=400):
            for _ in range(limit):
                if check():
                    return
                for t in tasks:
                    if t.done():
                        raise RuntimeError(f"{t.get_name()} exited early: {t.result()}")
                await asyncio.sleep(0.05)
            raise TimeoutError(label)

        gpio_adapter = None
        gpio_backend = None
        gpio_client = None
        if gpio_rows and sysfs_root is not None:
            wiring, allowed_lines, output_lines, initial_levels = parse_gpio_csv(hw_dir / "gpio.csv")
            input_pulls = {
                int(spec["line"]): initial_levels[int(spec["line"])]
                for spec in wiring.values()
                if spec["direction"] == "in"
            }
            backend_ref = {}

            def on_drive(line, value):
                b = backend_ref.get("backend")
                if b is not None:
                    b.on_drive(line, value)

            gpio_adapter = GpioBusAdapter(
                allowed_lines=allowed_lines,
                initial_levels=initial_levels,
                on_drive=on_drive,
            ).start()
            gpio_backend = LinuxGpioSimBackend(
                gpio_adapter,
                sysfs_root=sysfs_root,
                output_lines=output_lines,
                initial_pulls=input_pulls,
            ).start()
            backend_ref["backend"] = gpio_backend
            service_map["board.gpio"] = gpio_adapter.endpoint

        spi_entries = []
        for row in spi_rows:
            dev = Path(row["dev"])
            port_file = Path(f"/run/evv/{dev.name}.port")
            cmd = [
                str(BIN / "evv-cuse-spi"), "-f", "-s",
                f"--devname={dev.name}",
                f"--dc-line={dc_line}",
                "--listen=127.0.0.1:0",
                f"--port-file={port_file}",
            ]
            p = await asyncio.create_subprocess_exec(*cmd, env=env)
            tasks.append(asyncio.create_task(p.wait(), name=f"cuse-{dev.name}"))
            ep = await read_endpoint_async(port_file, f"port {dev.name}", tasks)
            await wait_task(lambda d=dev: checked_cuse(d), f"CUSE {dev}")
            svc = "board.display-spi"
            service_map[svc] = ep
            spi_entries.append((svc, dev))
            print(f"EVV CUSE {dev} ready ({ep})")

        i2c_entries = []
        for row in i2c_rows:
            dev = Path(row["dev"])
            addr = int(row.get("address") or "0x40", 0)
            port_file = Path(f"/run/evv/{dev.name}.port")
            cmd = [
                str(BIN / "evv-cuse-i2c"), "-f", "-s",
                f"--devname={dev.name}",
                "--listen=127.0.0.1:0",
                f"--port-file={port_file}",
            ]
            p = await asyncio.create_subprocess_exec(*cmd, env=env)
            tasks.append(asyncio.create_task(p.wait(), name=f"cuse-{dev.name}"))
            ep = await read_endpoint_async(port_file, f"port {dev.name}", tasks)
            await wait_task(lambda d=dev: checked_cuse(d), f"CUSE {dev}")
            svc = "board.servo-i2c"
            service_map[svc] = ep
            i2c_entries.append((svc, addr, dev))
            print(f"EVV CUSE {dev} ready ({ep})")

        services = Services(service_map)
        services.publish(SERVICES_PATH)

        if gpio_adapter is not None:
            gpio_client = GpioBridgeClient(connect_service(services, "board.gpio"), wiring).start()

        lcd_client = None
        if spi_entries:
            lcd_client = VirtualSpiLcd(
                connect_service(services, spi_entries[0][0]),
                width=240,
                height=240,
            ).start()

        pca_client = None
        if i2c_entries:
            pca_client = VirtualPca9685(
                connect_service(services, i2c_entries[0][0]),
                address=i2c_entries[0][1],
            ).start()

        panel_srv = VBusPanelServer(
            host="127.0.0.1",
            port=8080,
            gpio=gpio_client,
            pca9685=pca_client,
            lcd=lcd_client,
            lcd_driver="gc9a01" if lcd_client is not None else None,
            services_map=service_map,
        ).start()
        print("EVV vbus panel ready on 127.0.0.1:8080 (v1)")

        try:
            if has_body:
                effects_dir = "/run/gar/effects"
                sock_path = "/run/gar/friend.sock"
                common_env = {
                    **env,
                    "GAR_SIM_ENVIRONMENT": "evv-wsl",
                    "EVV_SIM_HARDWARE_DIR": str(hw_dir),
                    "EVV_SIM_EFFECTS_DIR": effects_dir,
                    "EVV_SIM_CONTROL_SOCKET": sock_path,
                    "EVV_BIN_DIR": str(bin_dir),
                    "EVV_BUILD_ID": build_id,
                    "EVV_FRIEND_LIVE": "0",
                    "EVV_LIVE_BROKER_CONFIG": "",
                    "ROBOT_PANEL_ORIGIN": "",
                }
                prep = await asyncio.create_subprocess_exec(
                    "/usr/bin/node", str(PROD / "simulation/prepare-effects.cjs"),
                    cwd=str(PROD), env=common_env,
                )
                if await prep.wait():
                    raise RuntimeError("prepare-effects.cjs failed")
                face_env = {
                    **common_env,
                    "EVV_EFFECTS_DIR": effects_dir,
                    "EVV_FRIEND_CONTROL_SOCKET": sock_path,
                }
                panel_env = common_env
            else:
                face_env = {
                    **env,
                    "EVV_BIN_DIR": str(bin_dir),
                    "EVV_FRIEND_LIVE": "0",
                }
                panel_env = {
                    **env,
                    "GAR_SIM_ENVIRONMENT": "evv-wsl",
                    "ROBOT_PANEL_ORIGIN": "",
                }

            face = await asyncio.create_subprocess_exec(
                "/usr/bin/node", str(run_face), cwd=str(PROD), env=face_env
            )
            tasks.append(asyncio.create_task(face.wait(), name="run-face"))

            panel = await asyncio.create_subprocess_exec(
                "/usr/bin/node", str(PROD / "simulation/server.cjs"), "--port", str(port),
                cwd=str(PROD), env=panel_env,
            )
            tasks.append(asyncio.create_task(panel.wait(), name="panel"))

            await wait_task(lambda: http_ok(f"http://127.0.0.1:{port}/health"), "myfriend-health", limit=600)
            relay = asyncio.create_task(tcp_relay(GUEST_IP, port, "127.0.0.1", port), name="tcp-relay")
            tasks.append(relay)
            os.write(1, f"EVV myfriend ready port {port} (vbus v1)\n".encode())
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                raise RuntimeError(f"{task.get_name()} exited: {task.result()}")
        finally:
            panel_srv.close()
            if pca_client is not None:
                pca_client.close()
            if lcd_client is not None:
                lcd_client.close()
            if gpio_client is not None:
                gpio_client.close()
            if gpio_backend is not None:
                gpio_backend.stop()
            if gpio_adapter is not None:
                gpio_adapter.close()

    asyncio.run(serve())


try:
    run()
except BaseException:
    traceback.print_exc()
    time.sleep(0.3)
    libc.reboot(0x4321FEDC)
    while True:
        time.sleep(1)
