"""Launch independent Evv Stream VMs and patch their virtual Ethernet ports together."""
import argparse
import json
import msvcrt
import select
import socket
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, Request
from runtime import verify_inputs, HERE, VMM, IMAGE, VMM_HASH, IMAGE_HASH, digest

BASE = HERE/"stream"
PORT = {"tx":8796, "rx":8797}
HOST = "127.0.0.1"
HTTP = build_opener(ProxyHandler({}))
MARK = BASE/"current.txt"
STOP = BASE/"stop.request"
OFF = BASE/"tx.off"


def directory():
    return BASE/"logs"/MARK.read_text().strip()


def url(role):
    return f"http://{HOST}:{PORT[role]}"


def api(role, path="", data=None):
    # The pinned Web Bridge and Product still expose these wire names.
    path = path or "/api/metrics/gar-stream-"+role
    body = json.dumps(data).encode() if data is not None else None
    req = Request(url(role)+path, body, {"Content-Type":"application/json"})
    with HTTP.open(req, timeout=2) as response:
        return json.load(response)


def lock():
    fd = (BASE/"stream.lock").open("a+b")
    fd.seek(0)
    try:
        msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fd.close()
        return None
    return fd


def running():
    fd = lock()
    if not fd:
        return True
    fd.close()
    return False


def launch(role, dest, index):
    image = BASE/f"{role}.cpio.gz"
    manifest = json.loads((BASE/"manifest.json").read_text())[role]
    if digest(image) != manifest["sha256"]:
        raise RuntimeError(f"Unexpected {image} checksum")
    verify_inputs("stream", manifest["files"])
    port = PORT[role]
    name = f"{role}{index}"
    net = f"consomme:hostfwd=tcp:{HOST}:{port}-:8080,hostfwd=tcp:{HOST}:{port+100}-:9100"
    cmd = [str(VMM), "--hypervisor", "whp", "--hv", "-p","2","-m","512M",
           "-k",str(IMAGE),"-r",str(image),"--com1",f"file={name}.log",
           "--net",net,"--guest-shutdown-action","exit:0","--guest-reset-action","exit:3",
           "--guest-crash-action","exit:4","-c",
           "console=ttyAMA0,115200 loglevel=4 panic=-1 rdinit=/init -- evv-stream"]
    with (dest/(name+".host.log")).open("wb") as log:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                             creationflags=subprocess.CREATE_NO_WINDOW, cwd=dest)
    print(name, "pid",p.pid, url(role), flush=True)
    return p


def shutdown(p):
    if p.poll() is None:
        try:
            p.stdin.write(b"quit\n")
            p.stdin.flush()
            p.wait(timeout=5)
        except (OSError,subprocess.TimeoutExpired):
            p.kill()
            p.wait()
    p.stdin.close()


def attach(role):
    with_guard = socket.create_connection((HOST, PORT[role]+100), timeout=.7)
    try:
        header = f"EVV-LAN {role}\n".encode()
        banner = b""
        while len(banner) < len(header):
            more = with_guard.recv(len(header)-len(banner))
            if not more:
                raise ConnectionError("No virtual LAN")
            banner += more
        if banner != header:
            raise ConnectionError("Wrong LAN endpoint")
        with_guard.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
        with_guard.settimeout(3)
        return with_guard
    except BaseException:
        with_guard.close()
        raise


def observe(stats, role, frame):
    stats[role+"_ethernet"] += 1
    if frame[12:14] != b"\x08\x00" or frame[23] != 17:
        return
    offset = 14 + 4*(frame[14] & 15)
    dst = int.from_bytes(frame[offset+2:offset+4], "big")
    if dst == 5601:
        stats[role+"_discovery_control"] += 1
        if frame[:6] == b"\xff"*6:
            stats[role+"_broadcast"] += 1
    if role == "tx" and dst == 5600 and len(frame) >= offset+20:
        rtp = frame[offset+8:]
        if rtp[0]>>6 == 2 and rtp[1]&127 == 26:
            stats["rtp_packets"] += 1
            stats["rtp_bytes"] += len(rtp)
            stats["rtp_frames"] += rtp[1]>>7
            stats["source"] = socket.inet_ntoa(frame[26:30])
            stats["destination"] = socket.inet_ntoa(frame[30:34])


def serve():
    guard = lock()
    if not guard:
        raise SystemExit("Stream session already running")
    if digest(VMM)!=VMM_HASH or digest(IMAGE)!=IMAGE_HASH:
        raise RuntimeError("OpenVMM or kernel differs from the verified build")
    for port in (*PORT.values(), *(i+100 for i in PORT.values())):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            s.bind((HOST,port))
    dest = BASE/"logs"/datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest.mkdir(parents=True)
    STOP.unlink(missing_ok=True)
    OFF.unlink(missing_ok=True)
    MARK.write_text(dest.name)
    print(dest,flush=True)
    guests, endpoints, buffers = {}, {}, {}
    stats = Counter()
    last = 0
    started = time.monotonic()
    tx_index = 0
    try:
        guests["rx"] = launch("rx",dest,1)
        while not STOP.exists():
            if OFF.exists() and "tx" in guests:
                if "tx" in endpoints:
                    endpoints.pop("tx").close()
                shutdown(guests.pop("tx"))
                print("TX powered off",flush=True)
            if not OFF.exists() and "tx" not in guests:
                tx_index += 1
                guests["tx"] = launch("tx",dest,tx_index)
                started = time.monotonic()
            for role,p in guests.items():
                if p.poll() is not None:
                    raise RuntimeError(f"{role} exited. See {dest}")
                if role not in endpoints:
                    try:
                        endpoints[role] = attach(role)
                        buffers[role] = bytearray()
                    except OSError:
                        if time.monotonic()-started > 35:
                            raise
            if endpoints:
                ready = select.select(list(endpoints.values()),[],[],.05)[0]
            else:
                time.sleep(.15)
                ready = []
            for role,s in list(endpoints.items()):
                if s not in ready:
                    continue
                data = s.recv(65536)
                if not data:
                    raise RuntimeError(f"{role} link closed")
                buf = buffers[role]
                buf.extend(data)
                other = endpoints.get("rx" if role=="tx" else "tx")
                while len(buf)>=2:
                    size = int.from_bytes(buf[:2],"big")
                    if not 14<=size<=1522:
                        raise RuntimeError("Invalid Ethernet length")
                    if len(buf)<size+2:
                        break
                    if other is not None:
                        other.sendall(buf[:size+2])
                        observe(stats,role,bytes(buf[2:size+2]))
                    del buf[:size+2]
            if time.monotonic()-last >= .4:
                report = {**stats,"links":sorted(endpoints),"tx_boot":tx_index,
                          "pids":{r:p.pid for r,p in guests.items()},"timestamp":time.time()}
                tmp = dest/"lan.tmp"
                tmp.write_text(json.dumps(report, indent=2))
                try:
                    tmp.replace(dest/"lan.json")
                except PermissionError:
                    pass
                last = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        for s in endpoints.values():
            s.close()
        for p in guests.values():
            shutdown(p)
        guard.close()


def start():
    if not running():
        with (BASE/"launcher.log").open("ab") as f:
            proc = subprocess.Popen([sys.executable,"-Bu",str(Path(__file__).resolve()),"run"],
                                    stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(90):
            if proc.poll() is not None:
                raise SystemExit("See stream/launcher.log and guest logs")
            try:
                if (running() and json.loads((directory()/"lan.json").read_text())["links"] == ["rx", "tx"]
                        and all(api(r) for r in PORT)):
                    break
            except (OSError,ValueError):
                pass
            time.sleep(.2)
    status()


def status():
    if not running():
        raise SystemExit("Stopped")
    print(directory())
    print((directory()/"lan.json").read_text())
    for role in PORT:
        if role=="tx" and OFF.exists():
            continue
        print(url(role),api(role))


def stop():
    if running():
        STOP.touch()
        for _ in range(150):
            if not running():
                break
            time.sleep(.1)
        else:
            raise SystemExit("Stop timeout")
    print("Stopped")


if __name__=="__main__":
    actions = {"start":start,"stop":stop,"run":serve,"status":status,
               "tx-off":OFF.touch, "tx-on":lambda:OFF.unlink(missing_ok=True)}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=actions)
    actions[parser.parse_args().action]()
