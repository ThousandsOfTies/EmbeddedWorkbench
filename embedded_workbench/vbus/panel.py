"""Pure-stdlib HTTP + RFC 6455 WebSocket panel server backed by v1 bus controllers (C)."""

from __future__ import annotations

import base64
import csv
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import socket
import struct
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from .devices import GpioBridgeClient, VirtualPca9685, VirtualSpiLcd

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def parse_gpio_csv(
    path: Path,
) -> tuple[dict[str, dict[str, object]], set[int], tuple[int, ...], dict[int, int]]:
    """Parse gpio.csv into (wiring, allowed_lines, output_lines, initial_levels)."""
    wiring: dict[str, dict[str, object]] = {}
    allowed_lines: set[int] = set()
    output_lines: list[int] = []
    initial_levels: dict[int, int] = {}

    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            name = (row.get("name") or "").strip()
            if not name:
                continue
            line = int(row["line"])
            raw_dir = (row.get("direction") or "").strip().lower()
            direction = "in" if raw_dir in {"in", "input"} else "out"
            active_low = (row.get("active") or "").strip().lower() == "low"
            allowed_lines.add(line)
            if direction == "out":
                output_lines.append(line)
                initial_levels[line] = 1 if active_low else 0
            else:
                pull = (row.get("pull") or "").strip().lower()
                if "up" in pull:
                    initial_levels[line] = 1
                elif "down" in pull:
                    initial_levels[line] = 0
                else:
                    initial_levels[line] = 1 if active_low else 0
            wiring[name] = {
                "line": line,
                "direction": direction,
                "active_low": active_low,
            }
    return wiring, allowed_lines, tuple(output_lines), initial_levels


def _ws_encode_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


def _ws_recv_exact(conn: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = conn.recv(n - len(buf))
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _ws_read_frame(conn: socket.socket) -> tuple[int, bytes] | None:
    head = _ws_recv_exact(conn, 2)
    if head is None:
        return None
    opcode = head[0] & 0x0F
    masked = bool(head[1] & 0x80)
    length = head[1] & 0x7F
    if length == 126:
        ext = _ws_recv_exact(conn, 2)
        if ext is None:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = _ws_recv_exact(conn, 8)
        if ext is None:
            return None
        length = struct.unpack("!Q", ext)[0]
    if length > 1_048_576:
        return None
    mask_key = _ws_recv_exact(conn, 4) if masked else b""
    if masked and mask_key is None:
        return None
    data = _ws_recv_exact(conn, length) if length else b""
    if data is None:
        return None
    if masked and data:
        data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
    return opcode, data


def _safe_resolve(base: Path | None, rel_path: str) -> Path | None:
    if base is None:
        return None
    base_resolved = base.resolve()
    clean = rel_path.lstrip("/") or "index.html"
    candidate = (base_resolved / clean).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


class _WsClient:
    def __init__(self, conn: socket.socket):
        self.conn = conn
        self.lock = threading.Lock()
        self.closed = False

    def send_json(self, obj: dict[str, object]) -> bool:
        data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return self.send_raw(_ws_encode_frame(data, 0x1))

    def send_raw(self, frame_bytes: bytes) -> bool:
        with self.lock:
            if self.closed:
                return False
            try:
                self.conn.sendall(frame_bytes)
                return True
            except OSError:
                self.closed = True
                return False

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
        try:
            self.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.conn.close()
        except OSError:
            pass


class VBusPanelServer:
    """HTTP + WebSocket UI/test server wired directly to v1 controllers (C)."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        panel_dir: Path | None = None,
        components_dir: Path | None = None,
        gpio: GpioBridgeClient | None = None,
        pca9685: VirtualPca9685 | None = None,
        lcd: VirtualSpiLcd | None = None,
        lcd_driver: str | None = None,
        metrics_dir: Path | None = None,
        services_map: dict[str, str] | None = None,
        extra_get: Callable[[str, BaseHTTPRequestHandler], bool] | None = None,
        extra_post: Callable[[str, dict[str, object], BaseHTTPRequestHandler], bool] | None = None,
    ):
        self.host = host
        self._requested_port = port
        self.panel_dir = Path(panel_dir) if panel_dir is not None else None
        self.components_dir = Path(components_dir) if components_dir is not None else None
        self.gpio = gpio
        self.pca9685 = pca9685
        self.lcd = lcd
        self.lcd_driver = lcd_driver
        self.metrics_dir = Path(metrics_dir) if metrics_dir is not None else None
        self.services_map = dict(services_map or {})
        self.extra_get = extra_get
        self.extra_post = extra_post

        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._ws_lock = threading.Lock()
        self._ws_clients: list[_WsClient] = []
        self._btn_lock = threading.Lock()
        self._btn_tokens: dict[str, object] = {}
        self._timers: list[threading.Timer] = []
        self._closing = False
        self._last_frame_push = 0.0
        self._rotary_lock = threading.Lock()
        self._rotary_counter = 0
        self._rotary_pressed = False
        self._rotary_spec: dict[str, int] | None = None

        if self.gpio is not None:
            self.gpio.set_output_callback(self._on_gpio_output)
            wiring = getattr(self.gpio, "_wiring", {})
            if "encoder_a" in wiring and "encoder_b" in wiring:
                spec: dict[str, int] = {
                    "a": int(wiring["encoder_a"]["line"]),
                    "b": int(wiring["encoder_b"]["line"]),
                }
                if "encoder_sw" in wiring:
                    spec["sw"] = int(wiring["encoder_sw"]["line"])
                self._rotary_spec = spec

        if self.lcd is not None and self.lcd_driver:
            self.lcd.set_frame_callback(self._on_lcd_frame)

    @property
    def port(self) -> int:
        if self._httpd is None:
            raise RuntimeError("VBusPanelServer is not started")
        return int(self._httpd.server_port)

    def url(self, path: str = "/") -> str:
        connect_host = "127.0.0.1" if self.host in {"0.0.0.0", ""} else self.host
        return f"http://{connect_host}:{self.port}{path}"

    def _on_gpio_output(self, _name: str, line: int, value: bool) -> None:
        self.broadcast({"type": "led", "line": line, "value": value})

    def _on_lcd_frame(self) -> None:
        if self.lcd is None or not self.lcd_driver:
            return
        now = time.monotonic()
        if now - self._last_frame_push < 0.05:
            return
        with self._ws_lock:
            if not self._ws_clients:
                return
        self._last_frame_push = now
        raw = self.lcd.raw_frame()
        self.broadcast(
            {
                "type": self.lcd_driver,
                "width": self.lcd.width,
                "height": self.lcd.height,
                "pixels": base64.b64encode(raw).decode("ascii"),
            }
        )

    def rotate(self, direction: int) -> int:
        if self.gpio is None or self._rotary_spec is None:
            raise ValueError("No rotary encoder connected")
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError("direction must be 1 or -1")
        # KY-040 active-low quadrature: idle (1,1) -> pressed/active states -> idle (1,1)
        # GpioBridgeClient uses logical active state (False=high/idle, True=low/active when active-low;
        # send raw electrical levels directly via send_level when available).
        steps = [(0, 1), (0, 0), (1, 0), (1, 1)] if direction > 0 else [(1, 0), (0, 0), (0, 1), (1, 1)]
        with self._rotary_lock:
            for a_lvl, b_lvl in steps:
                self.gpio.set_level(self._rotary_spec["a"], a_lvl)
                self.gpio.set_level(self._rotary_spec["b"], b_lvl)
                time.sleep(0.005)
            self._rotary_counter += direction
            counter = self._rotary_counter
        self.broadcast({"type": "rotary", "counter": counter})
        return counter

    def rotary_press(self, duration_ms: int = 100) -> None:
        if self.gpio is None or self._rotary_spec is None or "sw" not in self._rotary_spec:
            raise ValueError("No rotary switch connected")
        with self._rotary_lock:
            self._rotary_pressed = True
            self.gpio.set_input("encoder_sw", True)
        try:
            time.sleep(max(20, min(2000, duration_ms)) / 1000.0)
        finally:
            with self._rotary_lock:
                self._rotary_pressed = False
                self.gpio.set_input("encoder_sw", False)

    def broadcast(self, message: dict[str, object]) -> None:
        with self._ws_lock:
            clients = list(self._ws_clients)
        dead: list[_WsClient] = []
        for client in clients:
            if not client.send_json(message):
                dead.append(client)
        if dead:
            with self._ws_lock:
                for client in dead:
                    if client in self._ws_clients:
                        self._ws_clients.remove(client)
                    client.close()

    def state(self) -> dict[str, object]:
        devices: list[str] = []
        hw: dict[str, object] = {}
        gpio_state: dict[str, object] = {"buttons": {}, "leds": {}}
        if self.gpio is not None:
            hw_gpio, state_gpio = self.gpio.wiring_metadata()
            if self._rotary_spec is not None:
                hw_gpio["rotary"] = dict(self._rotary_spec)
                state_gpio["rotary"] = {
                    "counter": self._rotary_counter,
                    "pressed": self._rotary_pressed,
                }
            hw["gpio"] = hw_gpio
            gpio_state = state_gpio
        payload: dict[str, object] = {
            "protocol": "v1",
            "services": self.services_map,
            "hardware": hw,
            "gpio": gpio_state,
        }
        if self.pca9685 is not None:
            devices.append("pca9685")
            payload["i2c"] = {"pca9685": self.pca9685.snapshot()}
        if self.lcd is not None:
            lcd_info: dict[str, object] = {
                "width": self.lcd.width,
                "height": self.lcd.height,
                "sha256": self.lcd.frame_sha256(),
                "backlight": self.lcd.backlight,
                "resetCount": self.lcd.reset_count,
            }
            spi_map: dict[str, object] = {"lcd": lcd_info}
            if self.lcd_driver:
                devices.append(self.lcd_driver)
                drv_info: dict[str, object] = {
                    "width": self.lcd.width,
                    "height": self.lcd.height,
                    "sha256": lcd_info["sha256"],
                }
                if self.lcd.painted > 0:
                    drv_info["pixels"] = base64.b64encode(self.lcd.raw_frame()).decode("ascii")
                spi_map[self.lcd_driver] = drv_info
            payload["spi"] = spi_map
        hw["devices"] = devices
        return payload

    def _resolve_button_name(self, data: dict[str, object]) -> str:
        if self.gpio is None:
            raise ValueError("No GPIO bridge connected")
        if "name" in data and isinstance(data["name"], str):
            return data["name"]
        if "line" in data and type(data["line"]) is int:
            name = self.gpio.line_to_name(data["line"])
            if name is not None:
                return name
        raise ValueError("Unknown button name or line")

    def _set_button(self, name: str, pressed: bool) -> None:
        assert self.gpio is not None
        with self._btn_lock:
            self._btn_tokens.pop(name, None)
        self.gpio.set_input(name, pressed)

    def _press_button(self, name: str, duration_ms: int) -> None:
        assert self.gpio is not None
        token = object()
        with self._btn_lock:
            self._btn_tokens[name] = token
        self.gpio.set_input(name, True)

        def release():
            if self._closing:
                return
            with self._btn_lock:
                if self._btn_tokens.get(name) is not token:
                    return
                self._btn_tokens.pop(name, None)
            try:
                self.gpio.set_input(name, False)
            except Exception:
                pass

        timer = threading.Timer(duration_ms / 1000.0, release)
        timer.daemon = True
        with self._btn_lock:
            self._timers.append(timer)
        timer.start()

    def _make_handler(self):
        panel = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _reply_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def _reply_json(self, obj: dict[str, object], status: int = 200) -> None:
                data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
                self._reply_bytes(data, "application/json; charset=utf-8", status)

            def _handle_ws(self) -> None:
                key = self.headers.get("Sec-WebSocket-Key")
                if not key:
                    self._reply_json({"ok": False, "error": "Missing Sec-WebSocket-Key"}, 400)
                    return
                accept = base64.b64encode(hashlib.sha1((key + _WS_MAGIC).encode("ascii")).digest()).decode("ascii")
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.end_headers()
                self.wfile.flush()

                conn = self.connection
                client = _WsClient(conn)
                with panel._ws_lock:
                    panel._ws_clients.append(client)
                try:
                    client.send_json({"type": "init", "state": panel.state()})
                    while not panel._closing:
                        frame = _ws_read_frame(conn)
                        if frame is None:
                            break
                        opcode, data = frame
                        if opcode == 0x8:  # close
                            client.send_raw(_ws_encode_frame(b"", 0x8))
                            break
                        if opcode == 0x9:  # ping
                            client.send_raw(_ws_encode_frame(data, 0xA))
                        elif opcode == 0x1:  # inbound JSON command
                            try:
                                msg = json.loads(data.decode("utf-8"))
                                if isinstance(msg, dict):
                                    mtype = msg.get("type")
                                    if mtype == "rotary_rotate":
                                        panel.rotate(int(msg.get("direction", 1)))
                                    elif mtype == "rotary_press":
                                        panel.rotary_press()
                            except Exception:
                                pass
                finally:
                    with panel._ws_lock:
                        if client in panel._ws_clients:
                            panel._ws_clients.remove(client)
                    client.close()
                self.close_connection = True

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
                    self._handle_ws()
                    return
                if path == "/api/state":
                    self._reply_json(panel.state())
                    return
                if path == "/api/frame":
                    if panel.lcd is None:
                        self._reply_json({"ok": False, "error": "No LCD connected"}, 404)
                        return
                    self._reply_bytes(panel.lcd.raw_frame(), "application/octet-stream")
                    return
                if path.startswith("/api/metrics/") and panel.metrics_dir is not None:
                    name = path[len("/api/metrics/"):]
                    if re.fullmatch(r"[A-Za-z0-9._-]+", name):
                        mfile = panel.metrics_dir / f"{name}.json"
                        if mfile.is_file():
                            self._reply_bytes(mfile.read_bytes(), "application/json; charset=utf-8")
                            return
                    self._reply_json({"ok": False, "error": "Metrics not found"}, 404)
                    return
                if panel.extra_get is not None and panel.extra_get(path, self):
                    return
                if path.startswith("/gar-components/"):
                    rel = path[len("/gar-components/"):]
                    target = _safe_resolve(panel.components_dir, rel)
                else:
                    target = _safe_resolve(panel.panel_dir, path)
                if target is None:
                    self._reply_json({"ok": False, "error": "Not found"}, 404)
                    return
                mime = _MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                self._reply_bytes(target.read_bytes(), mime)

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._reply_json({"ok": False, "error": "Invalid Content-Length"}, 400)
                    return
                if length > 65536:
                    self._reply_json({"ok": False, "error": "Payload too large"}, 413)
                    return
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("Expected JSON object")
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    self._reply_json({"ok": False, "error": str(exc)}, 400)
                    return

                try:
                    if path == "/api/button":
                        name = panel._resolve_button_name(data)
                        val = data.get("value")
                        if type(val) is not bool:
                            raise ValueError("value must be a boolean")
                        panel._set_button(name, val)
                        self._reply_json({"ok": True, "name": name, "value": val})
                        return
                    if path == "/api/button/press":
                        name = panel._resolve_button_name(data)
                        dur = data.get("duration_ms", 150)
                        if type(dur) is not int or not (0 <= dur <= 10_000):
                            raise ValueError("duration_ms must be in 0..10000")
                        panel._press_button(name, dur)
                        self._reply_json({"ok": True, "name": name, "duration_ms": dur})
                        return
                    if path == "/api/rotary/rotate":
                        direction = data.get("direction", 1)
                        counter = panel.rotate(direction)
                        self._reply_json({"ok": True, "counter": counter})
                        return
                    if path == "/api/rotary/press":
                        panel.rotary_press()
                        self._reply_json({"ok": True})
                        return
                    if panel.extra_post is not None and panel.extra_post(path, data, self):
                        return
                except Exception as exc:
                    self._reply_json({"ok": False, "error": str(exc)}, 400)
                    return
                self._reply_json({"ok": False, "error": "Not found"}, 404)

        return Handler

    def start(self) -> "VBusPanelServer":
        if self._httpd is not None:
            return self
        self._closing = False
        httpd = ThreadingHTTPServer((self.host, self._requested_port), self._make_handler())
        httpd.daemon_threads = True
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._closing = True
        with self._btn_lock:
            timers = list(self._timers)
            self._timers.clear()
        for t in timers:
            t.cancel()
        with self._ws_lock:
            clients = list(self._ws_clients)
            self._ws_clients.clear()
        for client in clients:
            client.close()
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
