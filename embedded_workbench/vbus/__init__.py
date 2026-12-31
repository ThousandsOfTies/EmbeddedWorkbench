"""Virtual device communication protocol v1 (bus-scoped TCP JSON Lines)."""

from .adapters import GpioBusAdapter, I2cBusAdapter, SpiBusAdapter, UartBusAdapter
from .bridges import LinuxGpioSimBackend, McuBusHarness
from .devices import (
    GpioBridgeClient,
    VirtualI2cMemory,
    VirtualPca9685,
    VirtualSpiLcd,
    VirtualSpiResponder,
    VirtualUartDevice,
    connect_service,
)
from .panel import VBusPanelServer, parse_gpio_csv
from .session import VBusSession
from .wire import (
    DEFAULT_TIMEOUT_MS,
    ERROR_CODES,
    MAX_I2C_ELEMENT_BYTES,
    MAX_I2C_MESSAGES,
    MAX_I2C_TOTAL_BYTES,
    MAX_LINE_BYTES,
    MAX_SPI_BYTES,
    MAX_UART_BYTES,
    REGISTRATION_TIMEOUT_S,
    LineFramer,
    ProtocolViolation,
    VBusError,
    decode_line,
    encode_line,
)

__all__ = [
    "DEFAULT_TIMEOUT_MS",
    "ERROR_CODES",
    "GpioBridgeClient",
    "GpioBusAdapter",
    "I2cBusAdapter",
    "LineFramer",
    "LinuxGpioSimBackend",
    "MAX_I2C_ELEMENT_BYTES",
    "MAX_I2C_MESSAGES",
    "MAX_I2C_TOTAL_BYTES",
    "MAX_LINE_BYTES",
    "MAX_SPI_BYTES",
    "MAX_UART_BYTES",
    "McuBusHarness",
    "ProtocolViolation",
    "REGISTRATION_TIMEOUT_S",
    "SpiBusAdapter",
    "UartBusAdapter",
    "VBusError",
    "VBusPanelServer",
    "VBusSession",
    "VirtualI2cMemory",
    "VirtualPca9685",
    "VirtualSpiLcd",
    "VirtualSpiResponder",
    "VirtualUartDevice",
    "connect_service",
    "decode_line",
    "encode_line",
    "parse_gpio_csv",
]
