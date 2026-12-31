"""Bus-scoped TCP servers (adapter side D) implementing virtual device protocol v1."""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable

from .wire import (
    DEFAULT_TIMEOUT_MS,
    ERROR_CODES,
    MAX_SPI_BYTES,
    MAX_UART_BYTES,
    REGISTRATION_TIMEOUT_S,
    LineFramer,
    ProtocolViolation,
    VBusError,
    recv_message,
    send_message,
    validate_bool,
    validate_bytes_list,
    validate_i2c_messages,
    validate_keys,
    validate_level,
    validate_timeout_ms,
)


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


def _parse_error_response(resp: dict[str, object]) -> None:
    if "error" in resp:
        validate_keys(resp, allowed={"error"}, required=("error",))
        code = resp["error"]
        if not isinstance(code, str) or code not in ERROR_CODES:
            raise ProtocolViolation(f"Invalid error code: {code!r}")
        raise VBusError(code, f"Controller returned {code}")


class _BaseBusServer:
    """Loopback TCP listener serving a single virtual bus."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self._host = host
        self._port = port
        self._server: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._closing = False
        self._bound_port: int | None = None
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        if self._bound_port is None:
            raise RuntimeError("Bus adapter is not started")
        return self._bound_port

    @property
    def endpoint(self) -> str:
        return f"tcp://{self._host}:{self.port}"

    def start(self) -> "_BaseBusServer":
        with self._lock:
            if self._server is not None:
                return self
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind((self._host, self._port))
            srv.listen(16)
            self._server = srv
            self._bound_port = srv.getsockname()[1]
            self._closing = False
            self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
            self._accept_thread.start()
        return self

    def _accept_loop(self) -> None:
        assert self._server is not None
        while not self._closing:
            try:
                conn, _ = self._server.accept()
            except OSError:
                break
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            if self._closing:
                _close_quietly(conn)
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        raise NotImplementedError

    def close(self) -> None:
        with self._lock:
            self._closing = True
            srv = self._server
            self._server = None
            self._cond.notify_all()
        _close_quietly(srv)
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _GpioClient:
    def __init__(self, conn: socket.socket, drive: set[int], watch: set[int]):
        self.conn = conn
        self.drive = drive
        self.watch = watch
        self.send_lock = threading.Lock()


class GpioBusAdapter(_BaseBusServer):
    """v1 GPIO bank adapter D."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        allowed_lines: set[int] | frozenset[int] | None = None,
        initial_levels: dict[int, int] | None = None,
        on_drive: Callable[[int, int], None] | None = None,
    ):
        super().__init__(host=host, port=port)
        self._allowed_lines = None if allowed_lines is None else frozenset(allowed_lines)
        self._levels: dict[int, int] = {}
        if initial_levels:
            for line, lvl in initial_levels.items():
                self._levels[int(line)] = validate_level(lvl)
        self._on_drive = on_drive
        self._clients: list[_GpioClient] = []
        self._driven_by: dict[int, _GpioClient] = {}
        self.last_error: str | None = None

    def _validate_line_list(self, value: object) -> list[int]:
        if not isinstance(value, list):
            raise ProtocolViolation("GPIO line list must be an array")
        seen: set[int] = set()
        out: list[int] = []
        for item in value:
            if type(item) is not int or item < 0:
                raise ProtocolViolation(f"Invalid GPIO line: {item!r}")
            if item in seen:
                raise ProtocolViolation(f"Duplicate GPIO line: {item}")
            seen.add(item)
            out.append(item)
        return out

    def _handle_client(self, conn: socket.socket) -> None:
        framer = LineFramer()
        queue: list[dict[str, object]] = []
        client: _GpioClient | None = None
        try:
            reg = recv_message(conn, framer, REGISTRATION_TIMEOUT_S, queue)
            validate_keys(reg, allowed={"drive", "watch"}, required=("drive", "watch"))
            drive_list = self._validate_line_list(reg["drive"])
            watch_list = self._validate_line_list(reg["watch"])
            drive_set, watch_set = set(drive_list), set(watch_list)
            if not drive_set and not watch_set:
                raise ProtocolViolation("GPIO registration cannot be empty")
            if drive_set & watch_set:
                raise ProtocolViolation("A GPIO line cannot be in both drive and watch")
            if self._allowed_lines is not None and not ((drive_set | watch_set) <= self._allowed_lines):
                raise ProtocolViolation("GPIO line is not in wiring", code="DENIED")

            with self._lock:
                if any(line in self._driven_by for line in drive_set):
                    raise ProtocolViolation("GPIO drive line already claimed", code="BUSY")
                client = _GpioClient(conn, drive_set, watch_set)
                self._clients.append(client)
                for line in drive_set:
                    self._driven_by[line] = client
                levels = {str(line): self._levels.get(line, 0) for line in sorted(drive_set | watch_set)}
                self._cond.notify_all()

            with client.send_lock:
                send_message(conn, {"levels": levels})

            while not self._closing:
                msg = recv_message(conn, framer, None, queue)
                validate_keys(msg, allowed={"line", "value"}, required=("line", "value"))
                line = msg["line"]
                if type(line) is not int or line not in client.drive:
                    raise ProtocolViolation(f"GPIO client cannot drive line {line!r}", code="DENIED")
                value = validate_level(msg["value"])
                with self._lock:
                    self._levels[line] = value
                if self._on_drive is not None:
                    self._on_drive(line, value)
        except VBusError as exc:
            if client is None and not self._closing:
                try:
                    send_message(conn, {"error": exc.code})
                except VBusError:
                    pass
            elif not self._closing and exc.code != "DISCONNECTED":
                self.last_error = str(exc)
        finally:
            if client is not None:
                with self._lock:
                    if client in self._clients:
                        self._clients.remove(client)
                    for line in list(client.drive):
                        if self._driven_by.get(line) is client:
                            del self._driven_by[line]
                    self._cond.notify_all()
            _close_quietly(conn)

    def wait_for_clients(self, count: int = 1, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while len(self._clients) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._closing:
                    raise VBusError("TIMEOUT", f"Timed out waiting for {count} GPIO client(s)")
                self._cond.wait(remaining)

    def get_level(self, line: int) -> int:
        with self._lock:
            return self._levels.get(line, 0)

    def set_output(self, line: int, value: int) -> None:
        lvl = validate_level(value)
        with self._lock:
            self._levels[line] = lvl
            targets = [c for c in self._clients if line in c.watch]
        for client in targets:
            try:
                with client.send_lock:
                    send_message(client.conn, {"line": line, "value": lvl})
            except VBusError:
                _close_quietly(client.conn)

    def close(self) -> None:
        with self._lock:
            clients = list(self._clients)
        super().close()
        for client in clients:
            _close_quietly(client.conn)


class _I2cPeer:
    def __init__(self, conn: socket.socket, framer: LineFramer, queue: list[dict[str, object]], address: int):
        self.conn = conn
        self.framer = framer
        self.queue = queue
        self.address = address


class I2cBusAdapter(_BaseBusServer):
    """v1 I2C bus adapter D with per-address routing and serialized bus ownership."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 0):
        super().__init__(host=host, port=port)
        self._peers: dict[int, _I2cPeer] = {}
        self._bus_lock = threading.Lock()
        self._held_address: int | None = None

    def _handle_client(self, conn: socket.socket) -> None:
        framer = LineFramer()
        queue: list[dict[str, object]] = []
        registered = False
        try:
            reg = recv_message(conn, framer, REGISTRATION_TIMEOUT_S, queue)
            validate_keys(reg, allowed={"address"}, required=("address",))
            addr = reg["address"]
            if type(addr) is not int or not (0 <= addr <= 0x7F):
                raise ProtocolViolation(f"Invalid 7-bit I2C address: {addr!r}")
            with self._lock:
                if addr in self._peers:
                    send_message(conn, {"error": "BUSY"})
                    _close_quietly(conn)
                    return
                self._peers[addr] = _I2cPeer(conn, framer, queue, addr)
                registered = True
                self._cond.notify_all()
            send_message(conn, {"ok": True})
        except VBusError as exc:
            if not registered and not self._closing:
                try:
                    send_message(conn, {"error": exc.code})
                except VBusError:
                    pass
            _close_quietly(conn)

    def wait_for_address(self, address: int, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while address not in self._peers:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._closing:
                    raise VBusError("TIMEOUT", f"I2C device 0x{address:02x} not connected")
                self._cond.wait(remaining)

    def _drop_peer(self, address: int, peer: _I2cPeer) -> None:
        with self._lock:
            if self._peers.get(address) is peer:
                del self._peers[address]
                self._cond.notify_all()
        _close_quietly(peer.conn)

    def transfer(
        self,
        address: int,
        messages: list[dict[str, object]],
        *,
        stop: bool = True,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> list[bytes]:
        if type(address) is not int or not (0 <= address <= 0x7F):
            raise ProtocolViolation(f"Invalid I2C address: {address!r}")
        validate_bool(stop)
        validate_timeout_ms(timeout_ms)
        normalized, read_lengths = validate_i2c_messages(messages)

        with self._bus_lock:
            if self._held_address is not None and self._held_address != address:
                raise VBusError("BUSY", f"I2C bus held by 0x{self._held_address:02x}")
            with self._lock:
                peer = self._peers.get(address)
            if peer is None:
                raise VBusError("NACK_ADDR", f"No controller registered at 0x{address:02x}")

            req: dict[str, object] = {"messages": normalized}
            if not stop:
                req["stop"] = False

            deadline = time.monotonic() + timeout_ms / 1000.0
            try:
                send_message(peer.conn, req)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VBusError("TIMEOUT", "I2C transfer timed out")
                resp = recv_message(peer.conn, peer.framer, remaining, peer.queue)
                _parse_error_response(resp)
                if not read_lengths:
                    validate_keys(resp, allowed={"ok"}, required=("ok",))
                    if resp["ok"] is not True:
                        raise ProtocolViolation("Expected {'ok': true}")
                    reads: list[bytes] = []
                else:
                    validate_keys(resp, allowed={"reads"}, required=("reads",))
                    raw_reads = resp["reads"]
                    if not isinstance(raw_reads, list) or len(raw_reads) != len(read_lengths):
                        raise ProtocolViolation("I2C reads array count mismatch")
                    reads = []
                    for expected_len, item in zip(read_lengths, raw_reads):
                        data = validate_bytes_list(item, min_len=expected_len, max_len=expected_len)
                        reads.append(data)
            except VBusError as exc:
                self._held_address = None
                if exc.code in {"TIMEOUT", "DISCONNECTED", "INVALID", "IO"}:
                    self._drop_peer(address, peer)
                raise

            self._held_address = None if stop else address
            return reads

    def stop_bus(self, address: int, *, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> None:
        validate_timeout_ms(timeout_ms)
        with self._bus_lock:
            if self._held_address != address:
                raise ProtocolViolation(f"I2C bus is not held by 0x{address:02x}")
            with self._lock:
                peer = self._peers.get(address)
            if peer is None:
                self._held_address = None
                raise VBusError("DISCONNECTED", f"I2C device 0x{address:02x} disconnected")
            try:
                send_message(peer.conn, {"stop": True})
                resp = recv_message(peer.conn, peer.framer, timeout_ms / 1000.0, peer.queue)
                _parse_error_response(resp)
                validate_keys(resp, allowed={"ok"}, required=("ok",))
                if resp["ok"] is not True:
                    raise ProtocolViolation("Expected {'ok': true} for I2C stop")
            except VBusError as exc:
                self._held_address = None
                if exc.code in {"TIMEOUT", "DISCONNECTED", "INVALID", "IO"}:
                    self._drop_peer(address, peer)
                raise
            self._held_address = None

    def close(self) -> None:
        with self._lock:
            peers = list(self._peers.values())
            self._peers.clear()
        super().close()
        for peer in peers:
            _close_quietly(peer.conn)


class SpiBusAdapter(_BaseBusServer):
    """v1 single-CS SPI bus adapter D."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        mode: int | None = None,
        hz: int | None = None,
    ):
        super().__init__(host=host, port=port)
        if mode is not None and (type(mode) is not int or not (0 <= mode <= 3)):
            raise ValueError(f"Invalid SPI mode: {mode!r}")
        if hz is not None and (type(hz) is not int or hz <= 0):
            raise ValueError(f"Invalid SPI frequency: {hz!r}")
        self._mode = mode
        self._hz = hz
        self._conn: socket.socket | None = None
        self._framer = LineFramer()
        self._queue: list[dict[str, object]] = []
        self._bus_lock = threading.Lock()
        self._cs_held = False

    def _handle_client(self, conn: socket.socket) -> None:
        with self._lock:
            if self._conn is not None:
                _close_quietly(conn)
                return
            self._conn = conn
            self._framer = LineFramer()
            self._queue = []
            self._cond.notify_all()

    def wait_for_client(self, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._conn is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._closing:
                    raise VBusError("TIMEOUT", "SPI controller not connected")
                self._cond.wait(remaining)

    def _drop_client(self) -> None:
        with self._lock:
            conn = self._conn
            self._conn = None
            self._cs_held = False
            self._cond.notify_all()
        _close_quietly(conn)

    def transfer(
        self,
        data: bytes | list[int],
        *,
        dc: int | None = None,
        read: bool = False,
        release: bool = True,
        mode: int | None = None,
        hz: int | None = None,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> bytes | None:
        raw = bytes(data) if isinstance(data, (bytes, bytearray)) else validate_bytes_list(data, max_len=MAX_SPI_BYTES)
        if not (1 <= len(raw) <= MAX_SPI_BYTES):
            raise ProtocolViolation(f"SPI transfer length {len(raw)} out of range 1..{MAX_SPI_BYTES}")
        validate_bool(read)
        validate_bool(release)
        validate_timeout_ms(timeout_ms)

        eff_mode = mode if mode is not None else self._mode
        eff_hz = hz if hz is not None else self._hz
        if eff_mode is not None and (type(eff_mode) is not int or not (0 <= eff_mode <= 3)):
            raise ProtocolViolation(f"Invalid SPI mode: {eff_mode!r}")
        if eff_hz is not None and (type(eff_hz) is not int or eff_hz <= 0):
            raise ProtocolViolation(f"Invalid SPI hz: {eff_hz!r}")

        req: dict[str, object] = {"data": list(raw)}
        if dc is not None:
            req["dc"] = validate_level(dc)
        if read:
            req["read"] = True
        if not release:
            req["release"] = False
        if mode is not None:
            req["mode"] = mode
        if hz is not None:
            req["hz"] = hz

        with self._bus_lock:
            with self._lock:
                conn = self._conn
                framer = self._framer
                queue = self._queue
            if conn is None:
                raise VBusError("DISCONNECTED", "SPI controller not connected")

            deadline = time.monotonic() + timeout_ms / 1000.0
            try:
                send_message(conn, req)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VBusError("TIMEOUT", "SPI transfer timed out")
                resp = recv_message(conn, framer, remaining, queue)
                _parse_error_response(resp)
                if read:
                    validate_keys(resp, allowed={"data"}, required=("data",))
                    miso = validate_bytes_list(resp["data"], min_len=len(raw), max_len=len(raw))
                else:
                    validate_keys(resp, allowed={"ok"}, required=("ok",))
                    if resp["ok"] is not True:
                        raise ProtocolViolation("Expected {'ok': true} for SPI write")
                    miso = None
            except VBusError:
                self._drop_client()
                raise

            self._cs_held = not release
            return miso

    def release_cs(self, *, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> None:
        validate_timeout_ms(timeout_ms)
        with self._bus_lock:
            if not self._cs_held:
                raise ProtocolViolation("SPI CS is not currently held")
            with self._lock:
                conn = self._conn
                framer = self._framer
                queue = self._queue
            if conn is None:
                self._cs_held = False
                raise VBusError("DISCONNECTED", "SPI controller disconnected")
            try:
                send_message(conn, {"release": True})
                resp = recv_message(conn, framer, timeout_ms / 1000.0, queue)
                _parse_error_response(resp)
                validate_keys(resp, allowed={"ok"}, required=("ok",))
                if resp["ok"] is not True:
                    raise ProtocolViolation("Expected {'ok': true} for SPI release")
            except VBusError:
                self._drop_client()
                raise
            self._cs_held = False

    def set_control(
        self,
        *,
        reset: int | None = None,
        backlight: int | None = None,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
    ) -> None:
        if (reset is None) == (backlight is None):
            raise ProtocolViolation("Specify exactly one of reset or backlight")
        validate_timeout_ms(timeout_ms)
        req: dict[str, object] = {}
        if reset is not None:
            req["reset"] = validate_level(reset)
        if backlight is not None:
            req["backlight"] = validate_level(backlight)

        with self._bus_lock:
            with self._lock:
                conn = self._conn
                framer = self._framer
                queue = self._queue
            if conn is None:
                raise VBusError("DISCONNECTED", "SPI controller not connected")
            try:
                send_message(conn, req)
                resp = recv_message(conn, framer, timeout_ms / 1000.0, queue)
                _parse_error_response(resp)
                validate_keys(resp, allowed={"ok"}, required=("ok",))
                if resp["ok"] is not True:
                    raise ProtocolViolation("Expected {'ok': true} for SPI control")
            except VBusError:
                self._drop_client()
                raise

    def close(self) -> None:
        self._drop_client()
        super().close()


class UartBusAdapter(_BaseBusServer):
    """v1 bidirectional byte-stream UART adapter D."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 0):
        super().__init__(host=host, port=port)
        self._conn: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._rx_buf = bytearray()
        self.last_error: str | None = None

    def _handle_client(self, conn: socket.socket) -> None:
        with self._lock:
            if self._conn is not None:
                _close_quietly(conn)
                return
            self._conn = conn
            self._cond.notify_all()

        framer = LineFramer()
        queue: list[dict[str, object]] = []
        try:
            while not self._closing:
                msg = recv_message(conn, framer, None, queue)
                validate_keys(msg, allowed={"data"}, required=("data",))
                data = validate_bytes_list(msg["data"], min_len=1, max_len=MAX_UART_BYTES)
                with self._cond:
                    self._rx_buf.extend(data)
                    self._cond.notify_all()
        except VBusError as exc:
            if not self._closing and exc.code != "DISCONNECTED":
                self.last_error = str(exc)
        finally:
            with self._lock:
                if self._conn is conn:
                    self._conn = None
                self._cond.notify_all()
            _close_quietly(conn)

    def wait_for_client(self, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._conn is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self._closing:
                    raise VBusError("TIMEOUT", "UART peer not connected")
                self._cond.wait(remaining)

    def send_tx(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            conn = self._conn
        if conn is None:
            raise VBusError("DISCONNECTED", "UART peer not connected")
        with self._send_lock:
            for offset in range(0, len(data), MAX_UART_BYTES):
                chunk = data[offset : offset + MAX_UART_BYTES]
                send_message(conn, {"data": list(chunk)})

    def read_rx(self, size: int, *, timeout: float = 2.0) -> bytes:
        deadline = time.monotonic() + timeout
        with self._cond:
            while len(self._rx_buf) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise VBusError("TIMEOUT", f"Expected {size} UART bytes, got {len(self._rx_buf)}")
                if self._conn is None and self._closing:
                    raise VBusError("DISCONNECTED", "UART closed")
                self._cond.wait(remaining)
            out = bytes(self._rx_buf[:size])
            del self._rx_buf[:size]
            return out

    def close(self) -> None:
        with self._lock:
            conn = self._conn
            self._conn = None
        super().close()
        _close_quietly(conn)
