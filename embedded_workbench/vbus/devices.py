"""Shared virtual controllers (client side C) for both Linux SBC and MCU adapters."""

from __future__ import annotations

import hashlib
import socket
import threading
import time
from typing import Callable
from urllib.parse import urlsplit

from ..services import Services
from .wire import (
    MAX_SPI_BYTES,
    MAX_UART_BYTES,
    LineFramer,
    ProtocolViolation,
    VBusError,
    recv_message,
    send_message,
    validate_bytes_list,
    validate_i2c_messages,
    validate_keys,
    validate_level,
)


def connect_service(services: Services, name: str, *, timeout: float = 5.0) -> socket.socket:
    """Resolve a named tcp:// endpoint via Services and open a connection."""
    parsed = urlsplit(services.resolve(name, "tcp"))
    sock = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    return sock


def _close_quietly(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class GpioBridgeClient:
    """Shared GPIO Bridge C handling polarity inversion exactly once."""

    def __init__(
        self,
        sock: socket.socket,
        wiring: dict[str, dict[str, object]],
        *,
        on_output_change: Callable[[str, int, bool], None] | None = None,
    ):
        self._sock = sock
        self._wiring = wiring
        self._on_output_change = on_output_change
        self._drive: list[int] = []
        self._watch: list[int] = []
        self._by_name: dict[str, tuple[int, str, bool]] = {}
        self._by_watch_line: dict[int, tuple[str, bool]] = {}
        for name, spec in wiring.items():
            line = int(spec["line"])
            direction = str(spec["direction"])
            active_low = bool(spec.get("active_low", False))
            if direction == "in":
                self._drive.append(line)
            elif direction == "out":
                self._watch.append(line)
                self._by_watch_line[line] = (name, active_low)
            else:
                raise ValueError(f"Invalid GPIO direction for {name}: {direction}")
            self._by_name[name] = (line, direction, active_low)

        self._levels: dict[int, int] = {}
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._send_lock = threading.Lock()
        self._closed = False
        self._framer = LineFramer()
        self._queue: list[dict[str, object]] = []
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    def start(self) -> "GpioBridgeClient":
        try:
            send_message(self._sock, {"drive": self._drive, "watch": self._watch})
            resp = recv_message(self._sock, self._framer, 5.0, self._queue)
            if "error" in resp:
                raise VBusError(str(resp["error"]), "GPIO registration failed")
            validate_keys(resp, allowed={"levels"}, required=("levels",))
            raw_levels = resp["levels"]
            if not isinstance(raw_levels, dict):
                raise ProtocolViolation("Expected object for GPIO levels")
            with self._lock:
                for k, v in raw_levels.items():
                    self._levels[int(k)] = validate_level(v)
        except Exception:
            _close_quietly(self._sock)
            raise
        self._thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._thread.start()
        return self

    def _rx_loop(self) -> None:
        try:
            while not self._closed:
                msg = recv_message(self._sock, self._framer, None, self._queue)
                validate_keys(msg, allowed={"line", "value"}, required=("line", "value"))
                line = msg["line"]
                if type(line) is not int or line not in self._by_watch_line:
                    raise ProtocolViolation(f"Unexpected GPIO notification for line {line!r}")
                lvl = validate_level(msg["value"])
                name, active_low = self._by_watch_line[line]
                logical = (lvl == 0) if active_low else (lvl == 1)
                callback = None
                with self._cond:
                    changed = self._levels.get(line) != lvl
                    self._levels[line] = lvl
                    self._cond.notify_all()
                    if changed:
                        callback = self._on_output_change
                if callback is not None:
                    callback(name, line, logical)
        except VBusError as exc:
            if not self._closed and exc.code != "DISCONNECTED":
                self.last_error = str(exc)
        finally:
            with self._cond:
                self._cond.notify_all()

    def set_input(self, name: str, active: bool) -> None:
        line, direction, active_low = self._by_name[name]
        if direction != "in":
            raise ValueError(f"GPIO {name!r} is not an input")
        level = (0 if active else 1) if active_low else (1 if active else 0)
        with self._send_lock:
            send_message(self._sock, {"line": line, "value": level})
        with self._lock:
            self._levels[line] = level

    def set_level(self, line: int, level: int) -> None:
        lvl = validate_level(level)
        if line not in self._drive:
            raise ValueError(f"GPIO line {line} is not driven by this client")
        with self._send_lock:
            send_message(self._sock, {"line": line, "value": lvl})
        with self._lock:
            self._levels[line] = lvl

    def press(self, name: str) -> None:
        self.set_input(name, True)

    def release(self, name: str) -> None:
        self.set_input(name, False)

    def output(self, name: str) -> bool:
        line, direction, active_low = self._by_name[name]
        if direction != "out":
            raise ValueError(f"GPIO {name!r} is not an output")
        with self._lock:
            lvl = self._levels.get(line, 0)
        return (lvl == 0) if active_low else (lvl == 1)

    def wait_output(self, name: str, expected: bool, *, timeout: float = 2.0) -> bool:
        line, direction, active_low = self._by_name[name]
        if direction != "out":
            raise ValueError(f"GPIO {name!r} is not an output")
        target_lvl = (0 if expected else 1) if active_low else (1 if expected else 0)
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._levels.get(line, 0) != target_lvl:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._closed:
                    return False
                self._cond.wait(remaining)
            return True

    def set_output_callback(self, callback: Callable[[str, int, bool], None] | None) -> None:
        with self._lock:
            self._on_output_change = callback

    def wiring_metadata(self) -> tuple[dict[str, object], dict[str, object]]:
        """Return (hardware.gpio metadata, current gpio logical states)."""
        buttons_meta = []
        leds_meta = []
        buttons_state: dict[str, bool] = {}
        leds_state: dict[str, bool] = {}
        with self._lock:
            for name, (line, direction, active_low) in self._by_name.items():
                lvl = self._levels.get(line, 1 if active_low else 0)
                active = (lvl == 0) if active_low else (lvl == 1)
                if direction == "in":
                    buttons_meta.append({"name": name, "line": line})
                    buttons_state[str(line)] = active
                else:
                    leds_meta.append({"name": name, "line": line})
                    leds_state[str(line)] = active
        return {"buttons": buttons_meta, "leds": leds_meta}, {"buttons": buttons_state, "leds": leds_state}

    def line_to_name(self, line: int) -> str | None:
        for name, (lnum, direction, _) in self._by_name.items():
            if lnum == line and direction == "in":
                return name
        return None

    def close(self) -> None:
        self._closed = True
        _close_quietly(self._sock)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _BaseI2cDevice:
    """Base loop for a v1 I2C virtual IC client C."""

    def __init__(self, sock: socket.socket, address: int):
        if not (0 <= address <= 0x7F):
            raise ValueError(f"Invalid 7-bit I2C address: {address}")
        self._sock = sock
        self.address = address
        self._framer = LineFramer()
        self._queue: list[dict[str, object]] = []
        self._closed = False
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    def start(self) -> "_BaseI2cDevice":
        try:
            send_message(self._sock, {"address": self.address})
            resp = recv_message(self._sock, self._framer, 5.0, self._queue)
            if "error" in resp:
                raise VBusError(str(resp["error"]), f"I2C registration rejected for 0x{self.address:02x}")
            validate_keys(resp, allowed={"ok"}, required=("ok",))
            if resp["ok"] is not True:
                raise ProtocolViolation("Expected {'ok': true} for I2C registration")
        except Exception:
            _close_quietly(self._sock)
            raise
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()
        return self

    def _serve_loop(self) -> None:
        try:
            while not self._closed:
                msg = recv_message(self._sock, self._framer, None, self._queue)
                if msg == {"stop": True}:
                    self.on_stop()
                    send_message(self._sock, {"ok": True})
                    continue
                validate_keys(msg, allowed={"messages", "stop"}, required=("messages",))
                normalized, _ = validate_i2c_messages(msg["messages"])
                reads: list[list[int]] = []
                for elem in normalized:
                    if "write" in elem:
                        self.on_write(bytes(elem["write"]))
                    else:
                        reads.append(list(self.on_read(int(elem["read"]))))
                if msg.get("stop", True) is True:
                    self.on_stop()
                if reads:
                    send_message(self._sock, {"reads": reads})
                else:
                    send_message(self._sock, {"ok": True})
        except VBusError as exc:
            if not self._closed and exc.code != "DISCONNECTED":
                self.last_error = str(exc)
        finally:
            _close_quietly(self._sock)

    def on_write(self, data: bytes) -> None:
        raise NotImplementedError

    def on_read(self, count: int) -> bytes:
        raise NotImplementedError

    def on_stop(self) -> None:
        pass

    def close(self) -> None:
        self._closed = True
        _close_quietly(self._sock)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class VirtualPca9685(_BaseI2cDevice):
    """Shared PCA9685 16-channel PWM controller model (v1 I2C client C)."""

    MODE1 = 0x00
    MODE2 = 0x01
    LED0_ON_L = 0x06
    ALL_LED_ON_L = 0xFA
    ALL_LED_OFF_H = 0xFD
    PRE_SCALE = 0xFE

    def __init__(self, sock: socket.socket, address: int = 0x40):
        super().__init__(sock, address)
        self._lock = threading.Lock()
        self._regs = bytearray(256)
        self._regs[self.MODE1] = 0x20  # auto-increment enabled by default for convenience
        self._regs[self.PRE_SCALE] = 0x1E
        for ch in range(16):
            self._regs[self.LED0_ON_L + ch * 4 + 3] = 0x10  # full off
        self._reg_ptr = 0
        self._expect_reg = True
        self._freq_configured = False

    def _write_reg(self, reg: int, val: int) -> None:
        reg &= 0xFF
        val &= 0xFF
        self._regs[reg] = val
        if reg == self.PRE_SCALE:
            self._freq_configured = True
        elif self.ALL_LED_ON_L <= reg <= self.ALL_LED_OFF_H:
            offset = reg - self.ALL_LED_ON_L
            for ch in range(16):
                self._regs[self.LED0_ON_L + ch * 4 + offset] = val

    def on_write(self, data: bytes) -> None:
        with self._lock:
            idx = 0
            if self._expect_reg:
                self._reg_ptr = data[0]
                self._expect_reg = False
                idx = 1
            for b in data[idx:]:
                self._write_reg(self._reg_ptr, b)
                self._reg_ptr = (self._reg_ptr + 1) & 0xFF

    def on_stop(self) -> None:
        with self._lock:
            self._expect_reg = True

    def on_read(self, count: int) -> bytes:
        with self._lock:
            out = bytes(self._regs[(self._reg_ptr + i) & 0xFF] for i in range(count))
            self._reg_ptr = (self._reg_ptr + count) & 0xFF
            return out

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            freq = (
                25_000_000.0 / (4096.0 * (self._regs[self.PRE_SCALE] + 1))
                if self._freq_configured
                else None
            )
            channels = []
            for ch in range(16):
                base = self.LED0_ON_L + ch * 4
                on = self._regs[base] | ((self._regs[base + 1] & 0x0F) << 8)
                off = self._regs[base + 2] | ((self._regs[base + 3] & 0x0F) << 8)
                full_on = bool(self._regs[base + 1] & 0x10)
                full_off = bool(self._regs[base + 3] & 0x10)
                channels.append({
                    "channel": ch,
                    "on": on,
                    "off": off,
                    "fullOn": full_on,
                    "fullOff": full_off,
                })
            return {"address": self.address, "frequencyHz": freq, "channels": channels}


class VirtualI2cMemory(_BaseI2cDevice):
    """Simple register-addressed I2C device used for isolation/routing tests."""

    def __init__(self, sock: socket.socket, address: int, initial: bytes = b""):
        super().__init__(sock, address)
        self._lock = threading.Lock()
        self._mem = bytearray(256)
        self._mem[: len(initial)] = initial[:256]
        self._ptr = 0

    def on_write(self, data: bytes) -> None:
        with self._lock:
            self._ptr = data[0]
            for i, b in enumerate(data[1:]):
                self._mem[(self._ptr + i) & 0xFF] = b

    def on_read(self, count: int) -> bytes:
        with self._lock:
            out = bytes(self._mem[(self._ptr + i) & 0xFF] for i in range(count))
            self._ptr = (self._ptr + count) & 0xFF
            return out


class VirtualSpiLcd:
    """Shared RGB565 SPI LCD model (ST7789P3 135x240, GC9A01 240x240, ILI9341 320x240)."""

    SWRESET = 0x01
    SLPOUT = 0x11
    DISPOFF = 0x28
    DISPON = 0x29
    CASET = 0x2A
    PASET = 0x2B
    RAMWR = 0x2C
    MADCTL = 0x36
    COLMOD = 0x3A
    RAMWRC = 0x3C

    def __init__(
        self,
        sock: socket.socket,
        *,
        width: int = 240,
        height: int = 240,
        x_offset: int = 0,
        y_offset: int = 0,
        ram_width: int = 0,
        ram_height: int = 0,
        on_frame: Callable[[], None] | None = None,
    ):
        self._sock = sock
        self._on_frame = on_frame
        self.width = width
        self.height = height
        self.x_offset = x_offset
        self.y_offset = y_offset
        self.ram_width = ram_width or (width + x_offset)
        self.ram_height = ram_height or (height + y_offset)
        if x_offset < 0 or y_offset < 0 or x_offset + width > self.ram_width or y_offset + height > self.ram_height:
            raise ValueError("Invalid LCD viewport offset")
        self._lock = threading.Lock()
        self._fb = bytearray(width * height * 2)
        self._dc = 0
        self._cmd = 0
        self._args = bytearray()
        self._pending = bytearray()
        self._x0 = 0
        self._y0 = 0
        self._x1 = self.ram_width - 1
        self._y1 = self.ram_height - 1
        self._cx = 0
        self._cy = 0
        self._madctl = 0
        self.colmod = 0x55
        self.display_on = True
        self.ever_enabled = False
        self.sleeping = False
        self.backlight = 1
        self.reset_count = 0
        self.cs_releases = 0
        self.transfers = 0
        self.writes = 0
        self.painted = 0
        self.generation = 0

        self._framer = LineFramer()
        self._queue: list[dict[str, object]] = []
        self._closed = False
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None

    def start(self) -> "VirtualSpiLcd":
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()
        return self

    def set_frame_callback(self, callback: Callable[[], None] | None) -> None:
        with self._lock:
            self._on_frame = callback

    def _sw_reset(self) -> None:
        self._fb = bytearray(self.width * self.height * 2)
        self._cmd = 0
        self._args.clear()
        self._pending.clear()
        self._x0, self._y0 = 0, 0
        self._x1, self._y1 = self.ram_width - 1, self.ram_height - 1
        self._cx, self._cy = 0, 0
        self._madctl = 0
        self.display_on = False
        self.ever_enabled = False
        self.sleeping = True

    def _apply_cmd(self, cmd: int) -> None:
        self._cmd = cmd
        self._args.clear()
        if cmd != self.RAMWRC:
            self._pending.clear()
        if cmd == self.SWRESET:
            self._sw_reset()
        elif cmd == self.SLPOUT:
            self.sleeping = False
        elif cmd == self.DISPOFF:
            self.display_on = False
            self.ever_enabled = False
        elif cmd == self.DISPON:
            self.display_on = True
            self.ever_enabled = True
        elif cmd == self.RAMWR:
            self._cx, self._cy = self._x0, self._y0

    def _apply_data(self, data: bytes) -> None:
        if self._cmd in (self.CASET, self.PASET):
            self._args.extend(data)
            if len(self._args) >= 4:
                a0 = (self._args[0] << 8) | self._args[1]
                a1 = (self._args[2] << 8) | self._args[3]
                if self._cmd == self.CASET:
                    self._x0, self._x1 = min(a0, self.ram_width - 1), min(a1, self.ram_width - 1)
                else:
                    self._y0, self._y1 = min(a0, self.ram_height - 1), min(a1, self.ram_height - 1)
        elif self._cmd == self.COLMOD and data:
            self.colmod = data[-1]
        elif self._cmd == self.MADCTL and data:
            self._madctl = data[-1]
        elif self._cmd in (self.RAMWR, self.RAMWRC):
            if self._x0 > self._x1 or self._y0 > self._y1:
                return
            self._pending.extend(data)
            i = 0
            plen = len(self._pending)
            left = self.x_offset
            top = self.y_offset
            right = left + self.width
            bottom = top + self.height
            updated = False
            while i + 1 < plen:
                count = min(self._x1 - self._cx + 1, (plen - i) // 2)
                start = left if left > self._cx else self._cx
                end = right if right < (self._cx + count) else (self._cx + count)
                if top <= self._cy < bottom and start < end:
                    dst = 2 * ((self._cy - top) * self.width + (start - left))
                    src = i + 2 * (start - self._cx)
                    size = (end - start) * 2
                    self._fb[dst : dst + size] = self._pending[src : src + size]
                    self.painted += end - start
                    updated = True
                self._cx += count
                i += 2 * count
                if self._cx > self._x1:
                    self._cx = self._x0
                    if self._cy < self._y1:
                        self._cy += 1
                    else:
                        self._cy = self._y0
                        self.writes += 1
            if i:
                del self._pending[:i]
            if updated:
                self.generation += 1

    def _serve_loop(self) -> None:
        try:
            while not self._closed:
                msg = recv_message(self._sock, self._framer, None, self._queue)
                if msg == {"release": True}:
                    with self._lock:
                        self.cs_releases += 1
                    send_message(self._sock, {"ok": True})
                    continue
                if set(msg.keys()) == {"reset"}:
                    lvl = validate_level(msg["reset"])
                    with self._lock:
                        if lvl == 0:
                            self.reset_count += 1
                            self._sw_reset()
                    send_message(self._sock, {"ok": True})
                    continue
                if set(msg.keys()) == {"backlight"}:
                    lvl = validate_level(msg["backlight"])
                    with self._lock:
                        self.backlight = lvl
                    send_message(self._sock, {"ok": True})
                    continue

                validate_keys(
                    msg,
                    allowed={"data", "dc", "read", "release", "mode", "hz"},
                    required=("data",),
                )
                raw = validate_bytes_list(msg["data"], min_len=1, max_len=MAX_SPI_BYTES)
                frame_cb: Callable[[], None] | None = None
                with self._lock:
                    prev_gen = self.generation
                    if "dc" in msg:
                        self._dc = validate_level(msg["dc"])
                    if self._dc == 0:
                        for b in raw:
                            self._apply_cmd(b)
                    else:
                        self._apply_data(raw)
                    self.transfers += 1
                    if msg.get("release", True) is True:
                        self.cs_releases += 1
                    if self.generation != prev_gen and self._on_frame is not None:
                        frame_cb = self._on_frame
                if frame_cb is not None:
                    frame_cb()
                if msg.get("read", False):
                    send_message(self._sock, {"data": [0] * len(raw)})
                else:
                    send_message(self._sock, {"ok": True})
        except VBusError as exc:
            if not self._closed and exc.code != "DISCONNECTED":
                self.last_error = str(exc)
        finally:
            _close_quietly(self._sock)

    def pixel(self, x: int, y: int) -> int:
        with self._lock:
            idx = (y * self.width + x) * 2
            return (self._fb[idx] << 8) | self._fb[idx + 1]

    def raw_frame(self) -> bytes:
        with self._lock:
            return bytes(self._fb)

    def frame_sha256(self) -> str:
        with self._lock:
            return hashlib.sha256(self._fb).hexdigest()

    def close(self) -> None:
        self._closed = True
        _close_quietly(self._sock)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class VirtualSpiResponder:
    """Full-duplex test SPI responder C for synchronous MISO read testing."""

    def __init__(self, sock: socket.socket, handler: Callable[[bytes], bytes]):
        self._sock = sock
        self._handler = handler
        self._framer = LineFramer()
        self._queue: list[dict[str, object]] = []
        self._closed = False
        self._thread: threading.Thread | None = None
        self.cs_releases = 0

    def start(self) -> "VirtualSpiResponder":
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()
        return self

    def _serve_loop(self) -> None:
        try:
            while not self._closed:
                msg = recv_message(self._sock, self._framer, None, self._queue)
                if msg == {"release": True}:
                    self.cs_releases += 1
                    send_message(self._sock, {"ok": True})
                    continue
                raw = validate_bytes_list(msg["data"], min_len=1, max_len=MAX_SPI_BYTES)
                if msg.get("read", False):
                    reply = self._handler(raw)
                    send_message(self._sock, {"data": list(reply)})
                else:
                    self._handler(raw)
                    send_message(self._sock, {"ok": True})
                if msg.get("release", True) is True:
                    self.cs_releases += 1
        except VBusError:
            pass
        finally:
            _close_quietly(self._sock)

    def close(self) -> None:
        self._closed = True
        _close_quietly(self._sock)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class VirtualUartDevice:
    """Bidirectional UART peer C preserving NUL and newline bytes."""

    def __init__(self, sock: socket.socket, *, on_tx: Callable[[bytes], None] | None = None):
        self._sock = sock
        self._on_tx = on_tx
        self._framer = LineFramer()
        self._queue: list[dict[str, object]] = []
        self._tx_buf = bytearray()
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._send_lock = threading.Lock()
        self._closed = False
        self._thread: threading.Thread | None = None

    def start(self) -> "VirtualUartDevice":
        self._thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._thread.start()
        return self

    def _rx_loop(self) -> None:
        try:
            while not self._closed:
                msg = recv_message(self._sock, self._framer, None, self._queue)
                validate_keys(msg, allowed={"data"}, required=("data",))
                data = validate_bytes_list(msg["data"], min_len=1, max_len=MAX_UART_BYTES)
                with self._cond:
                    self._tx_buf.extend(data)
                    self._cond.notify_all()
                if self._on_tx is not None:
                    self._on_tx(data)
        except VBusError:
            pass
        finally:
            with self._cond:
                self._cond.notify_all()

    def write_rx(self, data: bytes) -> None:
        with self._send_lock:
            for offset in range(0, len(data), MAX_UART_BYTES):
                chunk = data[offset : offset + MAX_UART_BYTES]
                send_message(self._sock, {"data": list(chunk)})

    def read_tx(self, size: int, *, timeout: float = 2.0) -> bytes:
        deadline = time.monotonic() + timeout
        with self._cond:
            while len(self._tx_buf) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or (self._closed and len(self._tx_buf) < size):
                    raise VBusError("TIMEOUT", f"Expected {size} TX bytes, got {len(self._tx_buf)}")
                self._cond.wait(remaining)
            out = bytes(self._tx_buf[:size])
            del self._tx_buf[:size]
            return out

    def close(self) -> None:
        self._closed = True
        _close_quietly(self._sock)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
