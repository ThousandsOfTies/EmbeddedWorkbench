"""UTF-8 JSON Lines framing and strict validation for virtual device protocol v1."""

from __future__ import annotations

import json
import socket
import time

MAX_LINE_BYTES = 1_048_576
MAX_I2C_MESSAGES = 42
MAX_I2C_ELEMENT_BYTES = 65_535
MAX_I2C_TOTAL_BYTES = 131_072
MAX_SPI_BYTES = 131_072
MAX_UART_BYTES = 4_096

REGISTRATION_TIMEOUT_S = 5.0
STARTUP_TIMEOUT_S = 10.0
DEFAULT_TIMEOUT_MS = 1_000
MIN_TIMEOUT_MS = 1
MAX_TIMEOUT_MS = 60_000

ERROR_CODES = frozenset({
    "BUSY",
    "DENIED",
    "INVALID",
    "UNSUPPORTED",
    "NACK_ADDR",
    "NACK_DATA",
    "IO",
    "TIMEOUT",
    "DISCONNECTED",
})


class VBusError(Exception):
    """Protocol or transport error carrying a v1 error code."""

    def __init__(self, code: str, message: str = ""):
        self.code = code if code in ERROR_CODES else "IO"
        self.message = message or self.code
        super().__init__(f"{self.code}: {self.message}")


class ProtocolViolation(VBusError):
    """Raised when a peer violates the v1 wire contract."""

    def __init__(self, message: str, code: str = "INVALID"):
        super().__init__(code, message)


def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ProtocolViolation(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _reject_constant(token: str) -> object:
    raise ProtocolViolation(f"Non-standard JSON constant: {token!r}")


def encode_line(obj: dict[str, object]) -> bytes:
    if not isinstance(obj, dict):
        raise ProtocolViolation("Message must be a JSON object")
    try:
        payload = json.dumps(
            obj,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolViolation(f"Cannot encode JSON object: {exc}") from exc
    if len(payload) > MAX_LINE_BYTES:
        raise ProtocolViolation(f"JSON line exceeds {MAX_LINE_BYTES} bytes")
    return payload + b"\n"


def decode_line(raw: bytes) -> dict[str, object]:
    if not raw:
        raise ProtocolViolation("Empty JSON line")
    if len(raw) > MAX_LINE_BYTES:
        raise ProtocolViolation(f"JSON line exceeds {MAX_LINE_BYTES} bytes")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ProtocolViolation("UTF-8 BOM is forbidden")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProtocolViolation(f"Invalid UTF-8: {exc}") from exc
    if not text.strip():
        raise ProtocolViolation("Empty JSON line")
    try:
        obj = json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except ProtocolViolation:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise ProtocolViolation(f"Malformed JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ProtocolViolation("JSON message must be an object")
    return obj


def validate_keys(
    obj: dict[str, object],
    *,
    allowed: frozenset[str] | set[str],
    required: tuple[str, ...] | frozenset[str] | set[str] = (),
) -> None:
    keys = set(obj.keys())
    unknown = keys - set(allowed)
    if unknown:
        raise ProtocolViolation(f"Unknown keys: {sorted(unknown)}")
    missing = set(required) - keys
    if missing:
        raise ProtocolViolation(f"Missing keys: {sorted(missing)}")


def validate_bytes_list(
    value: object,
    *,
    min_len: int = 1,
    max_len: int = MAX_SPI_BYTES,
) -> bytes:
    if not isinstance(value, list):
        raise ProtocolViolation("Byte sequence must be a JSON array")
    if not (min_len <= len(value) <= max_len):
        raise ProtocolViolation(f"Byte sequence length {len(value)} out of range [{min_len}, {max_len}]")
    out = bytearray(len(value))
    for i, item in enumerate(value):
        if type(item) is not int or not (0 <= item <= 255):
            raise ProtocolViolation(f"Byte value at index {i} out of range 0..255: {item!r}")
        out[i] = item
    return bytes(out)


def validate_level(value: object) -> int:
    if type(value) is not int or value not in (0, 1):
        raise ProtocolViolation(f"Signal level must be 0 or 1, got {value!r}")
    return value


def validate_bool(value: object) -> bool:
    if type(value) is not bool:
        raise ProtocolViolation(f"Expected boolean, got {value!r}")
    return value


def validate_timeout_ms(timeout_ms: int) -> int:
    if type(timeout_ms) is not int or not (MIN_TIMEOUT_MS <= timeout_ms <= MAX_TIMEOUT_MS):
        raise ProtocolViolation(
            f"timeout_ms must be in [{MIN_TIMEOUT_MS}, {MAX_TIMEOUT_MS}], got {timeout_ms!r}"
        )
    return timeout_ms


def validate_i2c_messages(messages: object) -> tuple[list[dict[str, object]], list[int]]:
    if not isinstance(messages, list) or not (1 <= len(messages) <= MAX_I2C_MESSAGES):
        raise ProtocolViolation(f"I2C messages must contain 1..{MAX_I2C_MESSAGES} elements")
    normalized: list[dict[str, object]] = []
    read_lengths: list[int] = []
    total_write = 0
    total_read = 0
    for elem in messages:
        if not isinstance(elem, dict):
            raise ProtocolViolation("Each I2C message element must be an object")
        keys = set(elem.keys())
        if keys == {"write"}:
            data = validate_bytes_list(elem["write"], min_len=1, max_len=MAX_I2C_ELEMENT_BYTES)
            total_write += len(data)
            if total_write > MAX_I2C_TOTAL_BYTES:
                raise ProtocolViolation("I2C total write size exceeds limit")
            normalized.append({"write": list(data)})
        elif keys == {"read"}:
            count = elem["read"]
            if type(count) is not int or not (1 <= count <= MAX_I2C_ELEMENT_BYTES):
                raise ProtocolViolation(f"I2C read length out of range: {count!r}")
            total_read += count
            if total_read > MAX_I2C_TOTAL_BYTES:
                raise ProtocolViolation("I2C total read size exceeds limit")
            read_lengths.append(count)
            normalized.append({"read": count})
        else:
            raise ProtocolViolation("I2C message element must have exactly 'write' or 'read'")
    return normalized, read_lengths


class LineFramer:
    """Accumulates arbitrary TCP chunks into LF-delimited JSON objects."""

    def __init__(self, max_line_bytes: int = MAX_LINE_BYTES):
        self._max_line_bytes = max_line_bytes
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[dict[str, object]]:
        if not chunk:
            return []
        self._buf.extend(chunk)
        messages: list[dict[str, object]] = []
        while True:
            idx = self._buf.find(b"\n")
            if idx < 0:
                if len(self._buf) > self._max_line_bytes:
                    self._buf.clear()
                    raise ProtocolViolation(f"JSON line exceeds {self._max_line_bytes} bytes")
                break
            raw = bytes(self._buf[:idx])
            del self._buf[: idx + 1]
            messages.append(decode_line(raw))
        return messages

    def has_pending(self) -> bool:
        return bool(self._buf)


def send_message(sock: socket.socket, obj: dict[str, object]) -> None:
    data = encode_line(obj)
    try:
        sock.sendall(data)
    except OSError as exc:
        raise VBusError("DISCONNECTED", str(exc)) from exc


def recv_message(
    sock: socket.socket,
    framer: LineFramer,
    timeout: float | None,
    queue: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Receive one complete JSON object within timeout (monotonic clock)."""
    if queue:
        return queue.pop(0)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise VBusError("TIMEOUT", "Timed out waiting for message")
            sock.settimeout(remaining)
        else:
            sock.settimeout(None)
        try:
            chunk = sock.recv(4096)
        except socket.timeout as exc:
            raise VBusError("TIMEOUT", "Timed out waiting for message") from exc
        except OSError as exc:
            raise VBusError("DISCONNECTED", str(exc)) from exc
        if not chunk:
            raise VBusError("DISCONNECTED", "Peer closed connection")
        msgs = framer.feed(chunk)
        if msgs:
            if queue is not None and len(msgs) > 1:
                queue.extend(msgs[1:])
            return msgs[0]
