"""Acceptance tests for virtual device communication protocol v1 (all 9 items)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import py_compile
import socket
import tempfile
import threading
import time
import unittest
from urllib.request import ProxyHandler, Request, build_opener

from embedded_workbench.vbus import (
    GpioBridgeClient,
    GpioBusAdapter,
    I2cBusAdapter,
    LineFramer,
    LinuxGpioSimBackend,
    MAX_LINE_BYTES,
    McuBusHarness,
    ProtocolViolation,
    SpiBusAdapter,
    UartBusAdapter,
    VBusError,
    VBusPanelServer,
    VBusSession,
    VirtualI2cMemory,
    VirtualPca9685,
    VirtualSpiLcd,
    VirtualSpiResponder,
    VirtualUartDevice,
    connect_service,
    decode_line,
    parse_gpio_csv,
)


def _rgb565_bytes(pixels: list[int]) -> bytes:
    out = bytearray()
    for p in pixels:
        out.append((p >> 8) & 0xFF)
        out.append(p & 0xFF)
    return bytes(out)


class VBusAcceptanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    # 1. 分割・結合受信 & 厳格バリデーション
    def test_01_framing_split_coalesced_and_validation(self):
        raw_stream = b'{"drive":[17],"watch":[18]}\n{"line":17,"value":0}\n{"line":18,"value":1}\n'

        # 1 byte at a time
        f_split = LineFramer()
        got_split = []
        for b in raw_stream:
            got_split.extend(f_split.feed(bytes([b])))

        # All coalesced in one chunk
        f_bulk = LineFramer()
        got_bulk = f_bulk.feed(raw_stream)

        self.assertEqual(got_split, got_bulk)
        self.assertEqual(len(got_split), 3)
        self.assertFalse(f_split.has_pending())

        # Reject invalid lines
        for bad in [
            b"",
            b"   ",
            b'\xef\xbb\xbf{"ok":true}',
            b'{"a":1,"a":2}',
            b"[1,2,3]",
            b'{"x":NaN}',
            b"{" + b"a" * MAX_LINE_BYTES + b"}",
        ]:
            with self.subTest(bad=bad[:32]), self.assertRaises(ProtocolViolation):
                decode_line(bad)

        # Reject out-of-range byte & unknown key via I2C adapter
        i2c = I2cBusAdapter()
        with VBusSession({"bus.i2c": i2c}, self.root / "services.json") as services:
            with connect_service(services, "bus.i2c") as s:
                s.sendall(b'{"address":64,"extra":1}\n')
                self.assertIn(b'"error"', s.recv(1024))
            with VirtualPca9685(connect_service(services, "bus.i2c"), address=0x40):
                i2c.wait_for_address(0x40)
                with self.assertRaises(ProtocolViolation):
                    i2c.transfer(0x40, [{"write": [256]}])
                with self.assertRaises(ProtocolViolation):
                    i2c.transfer(0x40, [{"write": [-1]}])
                with self.assertRaises(ProtocolViolation):
                    i2c.transfer(0x40, [{"write": [True]}])

    # 2. 登録と隔離
    def test_02_i2c_registration_and_isolation(self):
        i2c = I2cBusAdapter()
        with VBusSession({"bus.i2c": i2c}, self.root / "services.json") as services:
            with (
                VirtualI2cMemory(connect_service(services, "bus.i2c"), 0x40, bytes([0xAA, 0x11])),
                VirtualI2cMemory(connect_service(services, "bus.i2c"), 0x3C, bytes([0x55, 0x22])),
            ):
                i2c.wait_for_address(0x40)
                i2c.wait_for_address(0x3C)

                # Only addressed device responds
                r40 = i2c.transfer(0x40, [{"write": [0]}, {"read": 2}])
                r3c = i2c.transfer(0x3C, [{"write": [0]}, {"read": 2}])
                self.assertEqual(r40, [bytes([0xAA, 0x11])])
                self.assertEqual(r3c, [bytes([0x55, 0x22])])

                # Duplicate 0x40 -> BUSY
                with self.assertRaises(VBusError) as ctx:
                    VirtualI2cMemory(connect_service(services, "bus.i2c"), 0x40).start()
                self.assertEqual(ctx.exception.code, "BUSY")

                # Unregistered 0x41 -> NACK_ADDR (without disturbing 0x40/0x3C)
                with self.assertRaises(VBusError) as ctx2:
                    i2c.transfer(0x41, [{"read": 1}])
                self.assertEqual(ctx2.exception.code, "NACK_ADDR")

                # Existing devices still work
                self.assertEqual(i2c.transfer(0x40, [{"write": [0]}, {"read": 1}]), [bytes([0xAA])])

    # 3. Blink（active-low 1 回反転、WebPanel なし）
    def test_03_gpio_blink_active_low_headless(self):
        events: list[tuple[int, int]] = []
        gpio = GpioBusAdapter(allowed_lines={17, 18}, initial_levels={17: 1, 18: 0})

        def on_drive(line: int, value: int):
            events.append((line, value))
            # Simulated app sees active-low press (0) -> lights LED (1)
            if line == 17:
                gpio.set_output(18, 1 if value == 0 else 0)

        gpio._on_drive = on_drive
        wiring = {
            "button": {"line": 17, "direction": "in", "active_low": True},
            "led": {"line": 18, "direction": "out", "active_low": False},
        }
        with VBusSession({"board.gpio": gpio}, self.root / "services.json") as services:
            with GpioBridgeClient(connect_service(services, "board.gpio"), wiring) as bridge:
                self.assertFalse(bridge.output("led"))
                bridge.press("button")
                self.assertTrue(bridge.wait_output("led", True, timeout=2.0))
                bridge.release("button")
                self.assertTrue(bridge.wait_output("led", False, timeout=2.0))
                # Polarity inverted exactly once: press -> 0, release -> 1
                self.assertEqual(events, [(17, 0), (17, 1)])

    # 4. PCA9685（一括読み出し vs 分割読み出し一致、周波数、ALL_LED_OFF）
    def test_04_pca9685_combined_and_split_reads(self):
        i2c = I2cBusAdapter()
        with VBusSession({"servo.i2c": i2c}, self.root / "services.json") as services:
            with VirtualPca9685(connect_service(services, "servo.i2c"), 0x40) as pca:
                i2c.wait_for_address(0x40)

                # Configure ~50Hz (PRE_SCALE=121) and ch0 off=307 (0x0133)
                i2c.transfer(0x40, [{"write": [0xFE, 121]}])
                i2c.transfer(0x40, [{"write": [0x06, 0x00, 0x00, 0x33, 0x01]}])

                # Combined repeated-START read
                combined = i2c.transfer(0x40, [{"write": [0x06]}, {"read": 4}])
                # Split read with stop=False + explicit stop
                i2c.transfer(0x40, [{"write": [0x06]}], stop=False)
                split = i2c.transfer(0x40, [{"read": 4}], stop=False)
                i2c.stop_bus(0x40)
                self.assertEqual(combined, split)
                self.assertEqual(combined[0], bytes([0x00, 0x00, 0x33, 0x01]))

                snap = pca.snapshot()
                self.assertAlmostEqual(snap["frequencyHz"], 25_000_000 / (4096 * 122), places=2)
                self.assertEqual(snap["channels"][0]["off"], 307)
                self.assertFalse(snap["channels"][0]["fullOff"])

                # Stop all outputs via ALL_LED_OFF_H (0xFD bit 4 = 0x10)
                i2c.transfer(0x40, [{"write": [0xFD, 0x10]}])
                snap_off = pca.snapshot()
                self.assertTrue(all(ch["fullOff"] for ch in snap_off["channels"]))

    # 5. SPI LCD（D/C 切替、一括 vs 分割でハッシュ一致、RESET 単独到達、3 種 LCD 対応）
    def test_05_spi_lcd_bulk_vs_split_and_reset(self):
        pixels = [0xF800, 0x07E0, 0x001F, 0xFFFF]
        pixel_bytes = _rgb565_bytes(pixels)
        for name, w, h in [("st7789p3", 135, 240), ("gc9a01", 240, 240), ("ili9341", 320, 240)]:
            with self.subTest(lcd=name):
                spi_a = SpiBusAdapter(mode=0, hz=40_000_000)
                spi_b = SpiBusAdapter(mode=0, hz=40_000_000)
                with (
                    VBusSession({"lcd.a": spi_a, "lcd.b": spi_b}, self.root / f"{name}.json") as services,
                    VirtualSpiLcd(connect_service(services, "lcd.a"), width=w, height=h) as lcd_a,
                    VirtualSpiLcd(connect_service(services, "lcd.b"), width=w, height=h) as lcd_b,
                ):
                    spi_a.wait_for_client()
                    spi_b.wait_for_client()

                    # Bulk write
                    spi_a.transfer([0x2A], dc=0, release=False)
                    spi_a.transfer([0, 0, 0, 1], dc=1)
                    spi_a.transfer([0x2B], dc=0, release=False)
                    spi_a.transfer([0, 0, 0, 1], dc=1)
                    spi_a.transfer([0x2C], dc=0, release=False)
                    spi_a.transfer(pixel_bytes, dc=1)

                    # Split 1-byte-at-a-time write (even splitting RGB565 high/low bytes)
                    spi_b.transfer([0x2A], dc=0, release=False)
                    spi_b.transfer([0, 0, 0, 1], dc=1, release=False)
                    spi_b.release_cs()
                    spi_b.transfer([0x2B], dc=0, release=False)
                    spi_b.transfer([0, 0, 0, 1], dc=1)
                    spi_b.transfer([0x2C], dc=0, release=False)
                    for i, byte in enumerate(pixel_bytes):
                        spi_b.transfer([byte], dc=1, release=(i == len(pixel_bytes) - 1))

                    self.assertEqual(lcd_a.frame_sha256(), lcd_b.frame_sha256())
                    self.assertEqual(lcd_a.pixel(0, 0), 0xF800)
                    self.assertEqual(lcd_a.pixel(1, 0), 0x07E0)
                    self.assertEqual(lcd_a.pixel(0, 1), 0x001F)
                    self.assertEqual(lcd_a.pixel(1, 1), 0xFFFF)

                    # Standalone RESET control line
                    spi_a.set_control(reset=0)
                    spi_a.set_control(reset=1)
                    self.assertEqual(lcd_a.reset_count, 1)
                    self.assertEqual(lcd_a.pixel(0, 0), 0x0000)

    # 6. SPI 同期読み出し（1 バイトずつ MISO、CS 保持、長さ不一致は失敗）
    def test_06_spi_sync_read_and_length_mismatch(self):
        spi = SpiBusAdapter(mode=0, hz=10_000_000)
        with VBusSession({"bus.spi": spi}, self.root / "services.json") as services:
            with VirtualSpiResponder(
                connect_service(services, "bus.spi"),
                lambda tx: bytes([0xAB]) if tx == b"\x00" else bytes([0x00] * len(tx)),
            ) as resp:
                spi.wait_for_client()
                miso = spi.transfer([0x00], read=True, release=False)
                self.assertEqual(miso, bytes([0xAB]))
                self.assertEqual(resp.cs_releases, 0)
                spi.release_cs()
                self.assertEqual(resp.cs_releases, 1)

        # Length mismatch must fail and drop connection
        spi2 = SpiBusAdapter(mode=0, hz=10_000_000)
        with VBusSession({"bus.spi2": spi2}, self.root / "services2.json") as services:
            with VirtualSpiResponder(
                connect_service(services, "bus.spi2"),
                lambda _tx: b"\x01\x02",  # wrong length for 1-byte request
            ):
                spi2.wait_for_client()
                with self.assertRaises(ProtocolViolation):
                    spi2.transfer([0x00], read=True)

    # 7. UART（双方向同時、NUL と改行、分割送信で完全一致）
    def test_07_uart_bidirectional_binary_and_nul(self):
        uart = UartBusAdapter()
        board_tx = b"AB\x00\nCD\r\n\x00\xff"
        peer_rx = b"OK\x00\r\nEND\n"
        with VBusSession({"board.uart": uart}, self.root / "services.json") as services:
            with VirtualUartDevice(connect_service(services, "board.uart")) as peer:
                uart.wait_for_client()
                got_tx: list[bytes] = []
                got_rx: list[bytes] = []

                def tx_worker():
                    for b in board_tx:
                        uart.send_tx(bytes([b]))
                    got_rx.append(uart.read_rx(len(peer_rx), timeout=2.0))

                def rx_worker():
                    for b in peer_rx:
                        peer.write_rx(bytes([b]))
                    got_tx.append(peer.read_tx(len(board_tx), timeout=2.0))

                t1 = threading.Thread(target=tx_worker)
                t2 = threading.Thread(target=rx_worker)
                t1.start(); t2.start()
                t1.join(timeout=3.0); t2.join(timeout=3.0)
                self.assertEqual(got_tx, [board_tx])
                self.assertEqual(got_rx, [peer_rx])

    # 8. 障害注入（応答前に C を停止 → 期限内に失敗し再送しない）
    def test_08_fault_injection_disconnect_and_timeout_no_retry(self):
        i2c = I2cBusAdapter()
        with VBusSession({"bus.i2c": i2c}, self.root / "services.json") as services:
            raw = connect_service(services, "bus.i2c")
            raw.sendall(b'{"address":64}\n')
            self.assertEqual(raw.recv(1024), b'{"ok":true}\n')
            i2c.wait_for_address(0x40)

            # Peer reads request then immediately dies without replying
            def kill_peer():
                raw.recv(4096)
                raw.close()

            killer = threading.Thread(target=kill_peer, daemon=True)
            killer.start()
            t0 = time.monotonic()
            with self.assertRaises(VBusError) as ctx:
                i2c.transfer(0x40, [{"write": [0x06, 0x01]}], timeout_ms=500)
            elapsed = time.monotonic() - t0
            self.assertEqual(ctx.exception.code, "DISCONNECTED")
            self.assertLess(elapsed, 1.5)

            # Subsequent transfer must NOT auto-reconnect/retry -> NACK_ADDR
            with self.assertRaises(VBusError) as ctx2:
                i2c.transfer(0x40, [{"write": [0x06, 0x02]}], timeout_ms=200)
            self.assertEqual(ctx2.exception.code, "NACK_ADDR")

            # Silent peer -> TIMEOUT within host monotonic deadline
            silent = connect_service(services, "bus.i2c")
            try:
                silent.sendall(b'{"address":64}\n')
                self.assertEqual(silent.recv(1024), b'{"ok":true}\n')
                i2c.wait_for_address(0x40)
                t1 = time.monotonic()
                with self.assertRaises(VBusError) as ctx3:
                    i2c.transfer(0x40, [{"read": 1}], timeout_ms=150)
                self.assertEqual(ctx3.exception.code, "TIMEOUT")
                self.assertLess(time.monotonic() - t1, 1.0)
            finally:
                silent.close()

    # 9. 移植性（Linux アダプターと MCU ハーネスから同一仮想 IC 実装へ同じ操作を与え一致確認）
    def test_09_portability_linux_and_mcu_share_same_virtual_controllers(self):
        # Mock Linux gpio-sim sysfs
        linux_sysfs = self.root / "gpio-sim"
        (linux_sysfs / "sim_gpio17").mkdir(parents=True)
        (linux_sysfs / "sim_gpio18").mkdir(parents=True)
        (linux_sysfs / "sim_gpio17" / "pull").write_text("pull-up\n", encoding="utf-8")
        (linux_sysfs / "sim_gpio18" / "value").write_text("0\n", encoding="utf-8")

        l_gpio = GpioBusAdapter(allowed_lines={17, 18}, initial_levels={17: 1, 18: 0})
        l_backend = LinuxGpioSimBackend(l_gpio, sysfs_root=linux_sysfs, output_lines=(18,), poll_interval_s=0.01)
        l_gpio._on_drive = l_backend.on_drive
        l_i2c = I2cBusAdapter()
        l_spi = SpiBusAdapter(mode=0, hz=40_000_000)

        m_gpio = GpioBusAdapter(allowed_lines={17, 18}, initial_levels={17: 1, 18: 0})
        m_i2c = I2cBusAdapter()
        m_spi = SpiBusAdapter(mode=0, hz=40_000_000)
        mcu = McuBusHarness(gpio=m_gpio, i2c=m_i2c, spi=m_spi)

        gpio_wiring = {
            "button": {"line": 17, "direction": "in", "active_low": True},
            "led": {"line": 18, "direction": "out", "active_low": False},
        }
        frame_bytes = _rgb565_bytes([0x1234, 0x5678, 0x9ABC, 0xDEF0])

        with (
            VBusSession(
                {
                    "linux.gpio": l_gpio,
                    "linux.i2c": l_i2c,
                    "linux.spi": l_spi,
                    "mcu.gpio": m_gpio,
                    "mcu.i2c": m_i2c,
                    "mcu.spi": m_spi,
                },
                self.root / "portable.json",
            ) as services,
            GpioBridgeClient(connect_service(services, "linux.gpio"), gpio_wiring) as l_btn,
            GpioBridgeClient(connect_service(services, "mcu.gpio"), gpio_wiring) as m_btn,
            VirtualPca9685(connect_service(services, "linux.i2c"), 0x40) as l_pca,
            VirtualPca9685(connect_service(services, "mcu.i2c"), 0x40) as m_pca,
            VirtualSpiLcd(connect_service(services, "linux.spi"), width=135, height=240) as l_lcd,
            VirtualSpiLcd(connect_service(services, "mcu.spi"), width=135, height=240) as m_lcd,
        ):
            l_backend.start()
            self.addCleanup(l_backend.stop)
            for a in (l_i2c, m_i2c):
                a.wait_for_address(0x40)
            for a in (l_spi, m_spi):
                a.wait_for_client()

            # Same logical GPIO button press
            l_btn.press("button")
            m_btn.press("button")
            pull_file = linux_sysfs / "sim_gpio17" / "pull"
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if pull_file.read_text(encoding="utf-8").strip() == "pull-down":
                    break
                time.sleep(0.01)
            self.assertEqual(pull_file.read_text(encoding="utf-8").strip(), "pull-down")
            (linux_sysfs / "sim_gpio18" / "value").write_text("1\n", encoding="utf-8")
            mcu.gpio_output(18, 1)
            self.assertTrue(l_btn.wait_output("led", True, timeout=2.0))
            self.assertTrue(m_btn.wait_output("led", True, timeout=2.0))

            # Linux combined I2C vs MCU split I2C
            l_i2c.transfer(0x40, [{"write": [0xFE, 121]}])
            l_i2c.transfer(0x40, [{"write": [0x06, 0, 0, 0x33, 1]}])
            l_read = l_i2c.transfer(0x40, [{"write": [0x06]}, {"read": 4}])[0]

            mcu.i2c_write(0x40, bytes([0xFE, 121]), stop=True)
            mcu.i2c_write(0x40, bytes([0x06, 0, 0, 0x33, 1]), stop=True)
            mcu.i2c_write(0x40, bytes([0x06]), stop=False)
            m_read = mcu.i2c_read(0x40, 4, stop=False)
            mcu.i2c_finish(0x40)

            self.assertEqual(l_read, m_read)
            self.assertEqual(l_pca.snapshot(), m_pca.snapshot())

            # Linux bulk SPI vs MCU split SPI
            l_spi.transfer([0x2A], dc=0, release=False)
            l_spi.transfer([0, 0, 0, 1], dc=1)
            l_spi.transfer([0x2B], dc=0, release=False)
            l_spi.transfer([0, 0, 0, 1], dc=1)
            l_spi.transfer([0x2C], dc=0, release=False)
            l_spi.transfer(frame_bytes, dc=1)

            mcu.spi_write_bytes(bytes([0x2A]), dc=0, release=False)
            mcu.spi_write_bytes(bytes([0, 0, 0, 1]), dc=1, release=True)
            mcu.spi_write_bytes(bytes([0x2B]), dc=0, release=False)
            mcu.spi_write_bytes(bytes([0, 0, 0, 1]), dc=1, release=True)
            mcu.spi_write_bytes(bytes([0x2C]), dc=0, release=False)
            for i in range(0, len(frame_bytes), 2):
                mcu.spi_write_bytes(frame_bytes[i : i + 2], dc=1, release=(i + 2 >= len(frame_bytes)))

            self.assertEqual(l_lcd.frame_sha256(), m_lcd.frame_sha256())

    # 10. VBusPanelServer (HTTP /api/state, /api/button, /api/button/press, /api/frame, RFC6455 /ws)
    def test_10_vbus_panel_http_and_websocket_and_frame(self):
        opener = build_opener(ProxyHandler({}))
        gpio_csv = self.root / "gpio.csv"
        gpio_csv.write_text(
            "name,chip,line,direction,role,active,pull\n"
            "button,/dev/gpiochip0,17,input,button,low,pull-up\n"
            "led,/dev/gpiochip0,18,output,led,high,\n",
            encoding="utf-8",
        )
        wiring, allowed, outputs, initial = parse_gpio_csv(gpio_csv)

        sysfs = self.root / "gpio-sim"
        (sysfs / "sim_gpio17").mkdir(parents=True)
        (sysfs / "sim_gpio18").mkdir(parents=True)
        (sysfs / "sim_gpio17" / "pull").write_text("pull-up\n", encoding="utf-8")
        (sysfs / "sim_gpio18" / "value").write_text("0\n", encoding="utf-8")

        gpio_adapter = GpioBusAdapter(allowed_lines=allowed, initial_levels=initial)
        backend = LinuxGpioSimBackend(gpio_adapter, sysfs_root=sysfs, output_lines=outputs, poll_interval_s=0.01)
        gpio_adapter._on_drive = backend.on_drive
        spi_adapter = SpiBusAdapter(mode=0, hz=40_000_000)

        with (
            VBusSession({"board.gpio": gpio_adapter, "board.spi": spi_adapter}, self.root / "panel_svc.json") as services,
            GpioBridgeClient(connect_service(services, "board.gpio"), wiring) as gpio_client,
            VirtualSpiLcd(connect_service(services, "board.spi"), width=135, height=240) as lcd,
            VBusPanelServer(gpio=gpio_client, lcd=lcd, services_map={"board.gpio": gpio_adapter.endpoint}) as panel,
        ):
            backend.start()
            self.addCleanup(backend.stop)
            spi_adapter.wait_for_client()

            # GET /api/state
            with opener.open(panel.url("/api/state"), timeout=2) as resp:
                state = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(state["protocol"], "v1")
            self.assertEqual(state["hardware"]["gpio"]["buttons"], [{"name": "button", "line": 17}])
            self.assertEqual(state["hardware"]["gpio"]["leds"], [{"name": "led", "line": 18}])

            # Connect RFC 6455 WebSocket to /ws
            ws_sock = socket.create_connection(("127.0.0.1", panel.port), timeout=2)
            try:
                ws_key = base64.b64encode(b"0123456789abcdef").decode("ascii")
                ws_sock.sendall(
                    (
                        f"GET /ws HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{panel.port}\r\n"
                        f"Upgrade: websocket\r\n"
                        f"Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {ws_key}\r\n"
                        f"Sec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("ascii")
                )
                buf = bytearray()
                while b"\r\n\r\n" not in buf:
                    buf.extend(ws_sock.recv(4096))
                sep = buf.index(b"\r\n\r\n")
                header = buf[:sep].decode("ascii")
                self.assertIn("101 Switching Protocols", header)
                rest = bytes(buf[sep + 4 :])

                def read_ws_json() -> dict[str, object]:
                    nonlocal rest
                    while len(rest) < 2:
                        rest += ws_sock.recv(4096)
                    length = rest[1] & 0x7F
                    offset = 2
                    if length == 126:
                        while len(rest) < 4:
                            rest += ws_sock.recv(4096)
                        length = int.from_bytes(rest[2:4], "big")
                        offset = 4
                    while len(rest) < offset + length:
                        rest += ws_sock.recv(4096)
                    payload = rest[offset : offset + length]
                    rest = rest[offset + length :]
                    return json.loads(payload.decode("utf-8"))

                init_msg = read_ws_json()
                self.assertEqual(init_msg["type"], "init")
                self.assertEqual(init_msg["state"]["protocol"], "v1")

                # POST /api/button press -> sysfs pull-down
                req = Request(
                    panel.url("/api/button"),
                    data=json.dumps({"line": 17, "value": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with opener.open(req, timeout=2) as resp:
                    self.assertTrue(json.loads(resp.read())["ok"])
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    if (sysfs / "sim_gpio17" / "pull").read_text(encoding="utf-8").strip() == "pull-down":
                        break
                    time.sleep(0.01)
                self.assertEqual((sysfs / "sim_gpio17" / "pull").read_text(encoding="utf-8").strip(), "pull-down")

                # Simulated LED output high -> WebSocket notification
                (sysfs / "sim_gpio18" / "value").write_text("1\n", encoding="utf-8")
                led_msg = read_ws_json()
                self.assertEqual(led_msg, {"type": "led", "line": 18, "value": True})

                # POST /api/button/press auto-releases back to pull-up
                req2 = Request(
                    panel.url("/api/button/press"),
                    data=json.dumps({"line": 17, "duration_ms": 60}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with opener.open(req2, timeout=2) as resp:
                    self.assertTrue(json.loads(resp.read())["ok"])
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    if (sysfs / "sim_gpio17" / "pull").read_text(encoding="utf-8").strip() == "pull-up":
                        break
                    time.sleep(0.01)
                self.assertEqual((sysfs / "sim_gpio17" / "pull").read_text(encoding="utf-8").strip(), "pull-up")
            finally:
                ws_sock.close()

            # GET /api/frame returns exact RGB565 buffer length
            with opener.open(panel.url("/api/frame"), timeout=2) as resp:
                self.assertEqual(len(resp.read()), 135 * 240 * 2)

    # 11. Legacy bridge dependencies removed from linux_sim.py & all OpenVMM profiles
    def test_11_no_legacy_bridge_in_linux_sim_and_openvmm_blink(self):
        pkg = Path(__file__).resolve().parents[1] / "embedded_workbench"
        targets = [
            pkg / "linux_sim.py",
            pkg / "openvmm/init_blink.py",
            pkg / "openvmm/build_blink.py",
            pkg / "openvmm/init_servopet.py",
            pkg / "openvmm/build_servopet.py",
            pkg / "openvmm/init_myfriend.py",
            pkg / "openvmm/build_myfriend.py",
            pkg / "openvmm/init_stream.py",
            pkg / "openvmm/build_stream.py",
        ]
        forbidden = ("GAR_HW_SIM_SOCK", "hardware.sock", "hw_sim.sock", "web-bridge", "aiohttp")
        for target in targets:
            text = target.read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, text, f"Legacy token {token!r} found in {target}")
            py_compile.compile(str(target), doraise=True)

    # 12. Raw-bus CUSE C adapters (D) contain zero IC-specific or legacy socket logic
    def test_12_vbus_cuse_raw_adapters_and_linux_sim_integration(self):
        from pathlib import PurePosixPath
        from embedded_workbench.linux_sim import device_specs

        cuse_dir = Path(__file__).resolve().parents[1] / "embedded_workbench/vbus/cuse"
        expected_files = (
            "Makefile",
            "i2c_rdwr_plan.h",
            "vbus_c.h",
            "vbus_c.c",
            "cuse_i2c.c",
            "cuse_spi.c",
            "test_vbus_c.c",
        )
        for name in expected_files:
            self.assertTrue((cuse_dir / name).is_file(), f"Missing {name}")

        forbidden = (
            "GAR_HW_SIM_SOCK",
            "hardware.sock",
            "pca9685_sim",
            "ili9341_sim",
            "mfrc522_sim",
            "vl53l0x_sim",
            "ssd1306_sim",
        )
        for name in ("vbus_c.h", "vbus_c.c", "cuse_i2c.c", "cuse_spi.c"):
            text = (cuse_dir / name).read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, text, f"Legacy token {token!r} found in {name}")

        hw = self.root / "hw"
        hw.mkdir()
        (hw / "i2c.csv").write_text("dev,driver\n/dev/i2c-10,pca9685\n", encoding="utf-8")
        (hw / "spi.csv").write_text(
            "dev,driver\n/dev/spidev0.0,gc9a01\n/dev/spidev0.1,ili9341\n/dev/spidev1.0,mfrc522\n",
            encoding="utf-8",
        )
        specs = device_specs(hw)
        self.assertEqual(specs[PurePosixPath("/dev/i2c-10")], "evv-cuse-i2c")
        self.assertEqual(specs[PurePosixPath("/dev/spidev0.0")], "evv-cuse-spi")
        self.assertEqual(specs[PurePosixPath("/dev/spidev0.1")], "evv-cuse-spi")
        self.assertEqual(specs[PurePosixPath("/dev/spidev1.0")], "evv-cuse-spi")

    # 13. Combined v1 panel exposing GPIO + PCA9685 + SPI LCD simultaneously
    def test_13_vbus_panel_combines_gpio_pca9685_and_spi_lcd(self):
        opener = build_opener(ProxyHandler({}))
        gpio_csv = self.root / "gpio_combo.csv"
        gpio_csv.write_text(
            "name,chip,line,direction,role,active,pull\n"
            "button,/dev/gpiochip0,17,input,button,low,pull-up\n"
            "led,/dev/gpiochip0,18,output,led,high,\n",
            encoding="utf-8",
        )
        wiring, allowed, _, initial = parse_gpio_csv(gpio_csv)
        gpio_a = GpioBusAdapter(allowed_lines=allowed, initial_levels=initial)
        i2c_a = I2cBusAdapter()
        spi_a = SpiBusAdapter(mode=0, hz=40_000_000)

        with (
            VBusSession({"board.gpio": gpio_a, "board.i2c-10": i2c_a, "board.spidev0.0": spi_a}, self.root / "combo.json") as services,
            GpioBridgeClient(connect_service(services, "board.gpio"), wiring) as gpio_c,
            VirtualPca9685(connect_service(services, "board.i2c-10"), address=0x40) as pca_c,
            VirtualSpiLcd(connect_service(services, "board.spidev0.0"), width=240, height=240) as lcd_c,
            VBusPanelServer(gpio=gpio_c, pca9685=pca_c, lcd=lcd_c, services_map={"board.i2c-10": i2c_a.endpoint}) as panel,
        ):
            i2c_a.wait_for_address(0x40)
            spi_a.wait_for_client()

            i2c_a.transfer(0x40, [{"write": [0x06, 0x00, 0x00, 0x33, 0x01]}])
            spi_a.transfer([0x2A], dc=0, release=False)
            spi_a.transfer([0, 0, 0, 1], dc=1)
            spi_a.transfer([0x2B], dc=0, release=False)
            spi_a.transfer([0, 0, 0, 1], dc=1)
            spi_a.transfer([0x2C], dc=0, release=False)
            spi_a.transfer(_rgb565_bytes([0xF800, 0x07E0, 0x001F, 0xFFFF]), dc=1)

            with opener.open(panel.url("/api/state"), timeout=2) as resp:
                state = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(state["protocol"], "v1")
            self.assertEqual(state["i2c"]["pca9685"]["channels"][0]["off"], 307)
            self.assertEqual(state["spi"]["lcd"]["width"], 240)
            self.assertEqual(state["spi"]["lcd"]["height"], 240)
            self.assertEqual(state["spi"]["lcd"]["sha256"], lcd_c.frame_sha256())

            with opener.open(panel.url("/api/frame"), timeout=2) as resp:
                frame = resp.read()
            self.assertEqual(len(frame), 240 * 240 * 2)
            self.assertEqual((frame[0] << 8) | frame[1], 0xF800)

    # 14. StickS3 ST7789P3 viewport offset, RAMWRC, counters, and UART on_tx callback
    def test_14_virtual_spi_lcd_viewport_offset_and_uart_callback(self):
        from embedded_workbench.vbus.adapters import UartBusAdapter
        from embedded_workbench.vbus.devices import VirtualUartDevice

        spi_a = SpiBusAdapter(mode=0, hz=40_000_000)
        uart_a = UartBusAdapter()
        seen_chunks: list[bytes] = []
        done = threading.Event()

        def on_tx(chunk: bytes) -> None:
            seen_chunks.append(chunk)
            if b"\n" in b"".join(seen_chunks):
                done.set()

        with (
            VBusSession(
                {"sticks3.display-spi": spi_a, "sticks3.uart": uart_a},
                self.root / "sticks3.json",
            ) as services,
            VirtualSpiLcd(
                connect_service(services, "sticks3.display-spi"),
                width=135,
                height=240,
                x_offset=52,
                y_offset=40,
                ram_width=240,
                ram_height=320,
            ) as lcd_c,
            VirtualUartDevice(
                connect_service(services, "sticks3.uart"),
                on_tx=on_tx,
            ) as uart_c,
        ):
            spi_a.wait_for_client()
            # ST7789P3 commands: COLMOD=0x55, DISPON, CASET(52..53), PASET(40..41), RAMWR + split RAMWRC
            spi_a.transfer([0x3A], dc=0, release=False)
            spi_a.transfer([0x55], dc=1)
            spi_a.transfer([0x29], dc=0)
            spi_a.transfer([0x2A], dc=0, release=False)
            spi_a.transfer([0, 52, 0, 53], dc=1)
            spi_a.transfer([0x2B], dc=0, release=False)
            spi_a.transfer([0, 40, 0, 41], dc=1)
            spi_a.transfer([0x2C], dc=0, release=False)
            # Send 3 bytes (odd boundary), then finish with RAMWRC
            first = _rgb565_bytes([0xF800, 0x07E0])[:3]
            rest = _rgb565_bytes([0xF800, 0x07E0])[3:] + _rgb565_bytes([0x001F, 0xFFFF])
            spi_a.transfer(first, dc=1, release=False)
            spi_a.transfer([0x3C], dc=0, release=False)
            spi_a.transfer(rest, dc=1)

            self.assertTrue(lcd_c.ever_enabled)
            self.assertEqual(lcd_c.colmod, 0x55)
            self.assertEqual(lcd_c.painted, 4)
            self.assertGreater(lcd_c.generation, 0)
            self.assertEqual(lcd_c.writes, 1)
            self.assertEqual(lcd_c.transfers, 11)
            self.assertEqual(lcd_c.pixel(0, 0), 0xF800)
            self.assertEqual(lcd_c.pixel(1, 0), 0x07E0)
            self.assertEqual(lcd_c.pixel(0, 1), 0x001F)
            self.assertEqual(lcd_c.pixel(1, 1), 0xFFFF)

            uart_a.send_tx(b"OK\x00Ready\n")
            self.assertTrue(done.wait(timeout=2.0))
            self.assertEqual(b"".join(seen_chunks), b"OK\x00Ready\n")
            self.assertEqual(uart_c.read_tx(len(b"OK\x00Ready\n")), b"OK\x00Ready\n")

    # 15. VBusPanelServer lcd_driver, metrics_dir, rotary encoder, and extra HTTP hooks
    def test_15_vbus_panel_lcd_driver_metrics_rotary_and_extra_hooks(self):
        import base64

        opener = build_opener(ProxyHandler({}))
        gpio_csv = self.root / "rotary.csv"
        gpio_csv.write_text(
            "name,chip,line,direction,role,active,pull\n"
            "encoder_a,/dev/gpiochip0,5,input,encoder,high,pull-up\n"
            "encoder_b,/dev/gpiochip0,6,input,encoder,high,pull-up\n"
            "encoder_sw,/dev/gpiochip0,7,input,button,low,pull-up\n",
            encoding="utf-8",
        )
        metrics_dir = self.root / "metrics"
        metrics_dir.mkdir()
        (metrics_dir / "gar-stream-rx.json").write_text('{"frames":{"fps":15.0}}', encoding="utf-8")

        wiring, allowed, _, initial = parse_gpio_csv(gpio_csv)
        edges: list[tuple[int, int]] = []
        gpio_a = GpioBusAdapter(
            allowed_lines=allowed,
            initial_levels=initial,
            on_drive=lambda line, val: edges.append((line, val)),
        )
        spi_a = SpiBusAdapter(mode=0, hz=10_000_000)

        def extra_get(path, handler):
            if path == "/api/custom":
                handler._reply_json({"ok": True, "custom": 1})
                return True
            return False

        def extra_post(path, data, handler):
            if path == "/api/custom":
                handler._reply_json({"ok": True, "echo": data.get("x")})
                return True
            return False

        with (
            VBusSession({"board.gpio": gpio_a, "board.spi": spi_a}, self.root / "ext.json") as services,
            GpioBridgeClient(connect_service(services, "board.gpio"), wiring) as gpio_c,
            VirtualSpiLcd(connect_service(services, "board.spi"), width=4, height=4) as lcd_c,
            VBusPanelServer(
                gpio=gpio_c,
                lcd=lcd_c,
                lcd_driver="gc9a01",
                metrics_dir=metrics_dir,
                extra_get=extra_get,
                extra_post=extra_post,
                services_map={"board.gpio": gpio_a.endpoint, "board.spi": spi_a.endpoint},
            ) as panel,
        ):
            spi_a.wait_for_client()
            spi_a.transfer([0x2A], dc=0, release=False)
            spi_a.transfer([0, 0, 0, 1], dc=1)
            spi_a.transfer([0x2B], dc=0, release=False)
            spi_a.transfer([0, 0, 0, 1], dc=1)
            spi_a.transfer([0x2C], dc=0, release=False)
            spi_a.transfer(_rgb565_bytes([0xF800, 0x07E0, 0x001F, 0xFFFF]), dc=1)

            with opener.open(panel.url("/api/state"), timeout=2) as resp:
                st = json.loads(resp.read().decode("utf-8"))
            self.assertIn("gc9a01", st["hardware"]["devices"])
            self.assertIn("gc9a01", st["spi"])
            self.assertEqual(len(base64.b64decode(st["spi"]["gc9a01"]["pixels"])), 4 * 4 * 2)
            self.assertEqual(st["hardware"]["gpio"]["rotary"], {"a": 5, "b": 6, "sw": 7})

            req = Request(
                panel.url("/api/rotary/rotate"),
                data=json.dumps({"direction": 1}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with opener.open(req, timeout=2) as resp:
                self.assertEqual(json.loads(resp.read())["counter"], 1)
            self.assertEqual(len(edges), 8)

            with opener.open(panel.url("/api/metrics/gar-stream-rx"), timeout=2) as resp:
                self.assertEqual(json.loads(resp.read())["frames"]["fps"], 15.0)
            with opener.open(panel.url("/api/custom"), timeout=2) as resp:
                self.assertEqual(json.loads(resp.read())["custom"], 1)
            req_c = Request(
                panel.url("/api/custom"),
                data=json.dumps({"x": 42}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with opener.open(req_c, timeout=2) as resp:
                self.assertEqual(json.loads(resp.read())["echo"], 42)


if __name__ == "__main__":
    unittest.main()
