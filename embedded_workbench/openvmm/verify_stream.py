"""Exercise the native sender/receiver pair. --interrupt deliberately power-cycles TX."""
import argparse
from base64 import b64decode
import hashlib
import json
import sys
import time

from stream import OFF, api, directory, running


def sample():
    return json.loads((directory()/"lan.json").read_text())


def metrics():
    f = api("rx")
    return {"decoded":f["frames"]["received_count"],
            "stream_lcd":f["frames"]["stream_display_update_count"],
            "lcd":f["frames"]["display_update_count"],
            "last_ns":f["frames"]["last_frame_monotonic_ns"],
            "lost":f["frames"]["lost_count"], "late":f["frames"]["late_count"],
            "source":f["sources"], "fps":f["frames"]["fps"]}


def wait(predicate, timeout=30, reason="stream transition"):
    deadline = time.monotonic()+timeout
    while time.monotonic()<deadline:
        if not running():
            raise RuntimeError("The pair stopped")
        if predicate():
            return
        time.sleep(.25)
    raise TimeoutError(f"Timed out waiting for {reason}")


def wait_for_video():
    """Counters from an earlier run or a paused VM do not indicate live video."""
    previous = metrics()
    rtp = sample().get("rtp_frames", 0)

    def advancing():
        current = metrics()
        # TX publishes its lease table on a different cadence from RX metrics.
        return (current["decoded"] > previous["decoded"]
                and current["stream_lcd"] > previous["stream_lcd"]
                and sample().get("rtp_frames", 0) > rtp
                and api("tx")["source"]["lease_count"] == 1)

    wait(advancing, reason="a TX lease and new RTP, decoded and displayed frames")


def record(name, use_tx=True):
    lan = sample()
    rx = metrics()
    tx = api("tx") if use_tx else None
    data = dict(lan=lan, rx=rx, tx=tx, time=time.time())
    raw = b64decode(api("rx", "/api/state")["spi"]["ili9341"]["pixels"], validate=True)
    if len(raw) != 320*240*2:
        raise RuntimeError("Wrong LCD frame size")
    data["panel_sha256"] = hashlib.sha256(raw).hexdigest()
    print(name, lan["pids"], "RTP",lan.get("rtp_frames",0),"RX",rx, "LCD SHA", data["panel_sha256"][:10],flush=True)
    result[name] = data
    output.write_text(json.dumps(result,indent=2)+"\n")
    return rx


def check_active(a,b):
    pair = [result[n] for n in [a,b]]
    first, last = pair
    for item in pair:
        assert item["rx"]["source"]["selected_id"] == "gar-stream-tx-sim"
        assert item["lan"]["links"] == ["rx","tx"]
        assert item["lan"]["source"] == "192.168.77.1"
        assert item["lan"]["destination"] == "192.168.77.2"
        assert item["tx"]["source"]["lease_count"] == 1
        assert item["tx"]["source"]["leases"][0]["stream_port"] == 5600
    assert last["lan"]["rtp_frames"] > first["lan"]["rtp_frames"], "No new RTP frames"
    assert last["rx"]["decoded"] > first["rx"]["decoded"], "RX decoding stalled"
    assert last["rx"]["stream_lcd"] > first["rx"]["stream_lcd"], "RX LCD stalled"
    assert first["panel_sha256"] != last["panel_sha256"], "WebPanel pixels did not change"
    count = last["rx"]["decoded"] - first["rx"]["decoded"]
    print(f"{count} new decoded frames, RX reports {last['rx']['fps']:.2f} fps", flush=True)


if __name__=="__main__":
    if not __debug__:
        sys.exit("Stream tests require Python assertions. Unset PYTHONOPTIMIZE.")
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--interrupt", action="store_true")
    opts=p.parse_args()
    if not running() or OFF.exists():
        sys.exit("Start the VM pair first.")
    result={}
    output=directory()/("interrupt.json" if opts.interrupt else "stream-test.json")
    wait_for_video()
    record("start")
    time.sleep(6)
    record("steady")
    check_active("start","steady")
    if opts.interrupt:
        try:
            OFF.touch()
            wait(lambda: sample()["links"]==["rx"])
            time.sleep(3)
            a=record("tx_off",False)
            time.sleep(3)
            b=record("tx_still_off",False)
        finally:
            OFF.unlink(missing_ok=True)
        wait(lambda: sample()["links"]==["rx","tx"] and metrics()["stream_lcd"]>b["stream_lcd"]+10)
        wait_for_video()
        record("resumed")
        time.sleep(6)
        record("stable_again")
        check_active("resumed","stable_again")
        assert a["decoded"] == b["decoded"] and a["stream_lcd"] == b["stream_lcd"]
        assert result["tx_off"]["lan"]["rtp_packets"] == result["tx_still_off"]["lan"]["rtp_packets"]
        assert len({item["lan"]["pids"]["rx"] for item in result.values()})==1
        assert result["resumed"]["lan"]["pids"]["tx"] != result["start"]["lan"]["pids"]["tx"]
    result["verdict"]="PASS"
    output.write_text(json.dumps(result,indent=2)+"\n")
    print("PASS", output)
