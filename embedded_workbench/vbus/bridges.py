"""Platform bridges attaching Linux gpio-sim or MCU emulator callbacks to v1 bus adapters."""

from __future__ import annotations

from pathlib import Path
import threading
import time

from .adapters import GpioBusAdapter, I2cBusAdapter, SpiBusAdapter, UartBusAdapter


class LinuxGpioSimBackend:
    """Syncs a GpioBusAdapter with Linux gpio-sim sysfs (injectable root for unit tests)."""

    def __init__(
        self,
        adapter: GpioBusAdapter,
        *,
        sysfs_root: Path,
        output_lines: list[int] | tuple[int, ...] = (),
        initial_pulls: dict[int, int] | None = None,
        poll_interval_s: float = 0.01,
    ):
        self.adapter = adapter
        self.sysfs_root = Path(sysfs_root)
        self.output_lines = tuple(output_lines)
        self.initial_pulls = dict(initial_pulls or {})
        self.poll_interval_s = poll_interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_outputs: dict[int, int] = {}

    def on_drive(self, line: int, value: int) -> None:
        line_dir = self.sysfs_root / f"sim_gpio{line}"
        pull_file = line_dir / "pull"
        if pull_file.exists():
            pull_file.write_text("pull-up\n" if value else "pull-down\n", encoding="utf-8")

    def _poll_once(self) -> None:
        for line in self.output_lines:
            value_file = self.sysfs_root / f"sim_gpio{line}" / "value"
            if not value_file.exists():
                continue
            raw = value_file.read_text(encoding="utf-8").strip()
            lvl = 1 if raw == "1" else 0
            if self._last_outputs.get(line) != lvl:
                self._last_outputs[line] = lvl
                self.adapter.set_output(line, lvl)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._poll_once()
            self._stop.wait(self.poll_interval_s)

    def start(self) -> "LinuxGpioSimBackend":
        self._stop.clear()
        for line, lvl in self.initial_pulls.items():
            self.on_drive(int(line), 1 if lvl else 0)
        self._poll_once()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


class McuBusHarness:
    """Translates MCU emulator peripheral callbacks (split I2C/SPI, GPIO, UART) into v1 adapters."""

    def __init__(
        self,
        *,
        gpio: GpioBusAdapter | None = None,
        i2c: I2cBusAdapter | None = None,
        spi: SpiBusAdapter | None = None,
        uart: UartBusAdapter | None = None,
    ):
        self.gpio = gpio
        self.i2c = i2c
        self.spi = spi
        self.uart = uart

    # II2CPeripheral-style split calls (hold bus until i2c_finish)
    def i2c_write(self, address: int, data: bytes, *, stop: bool = False) -> None:
        assert self.i2c is not None
        self.i2c.transfer(address, [{"write": list(data)}], stop=stop)

    def i2c_read(self, address: int, count: int, *, stop: bool = False) -> bytes:
        assert self.i2c is not None
        return self.i2c.transfer(address, [{"read": count}], stop=stop)[0]

    def i2c_finish(self, address: int) -> None:
        assert self.i2c is not None
        self.i2c.stop_bus(address)

    # ISPIPeripheral-style byte-by-byte synchronous calls
    def spi_transmit_byte(self, byte: int, *, dc: int | None = None, release: bool = False) -> int:
        assert self.spi is not None
        res = self.spi.transfer([byte], dc=dc, read=True, release=release)
        assert res is not None
        return res[0]

    def spi_write_bytes(self, data: bytes, *, dc: int | None = None, release: bool = True) -> None:
        assert self.spi is not None
        self.spi.transfer(data, dc=dc, read=False, release=release)

    def spi_finish(self) -> None:
        assert self.spi is not None
        self.spi.release_cs()

    def spi_reset(self, level: int) -> None:
        assert self.spi is not None
        self.spi.set_control(reset=level)

    def gpio_output(self, line: int, value: int) -> None:
        assert self.gpio is not None
        self.gpio.set_output(line, value)

    def uart_tx(self, data: bytes) -> None:
        assert self.uart is not None
        self.uart.send_tx(data)

    def uart_rx(self, size: int, *, timeout: float = 2.0) -> bytes:
        assert self.uart is not None
        return self.uart.read_rx(size, timeout=timeout)
