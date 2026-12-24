"""BoneIO Errors"""


class BoneIOException(Exception):
    """BoneIO standard exception."""


class GPIOInputException(BoneIOException):
    """GPIOInput Exception."""


class GPIOOutputException(BoneIOException):
    """GPIOInput Exception."""


class I2CError(BoneIOException):
    """I2C Exception."""


class OneWireError(BoneIOException):
    """One Wire Exception."""


class ConfigurationException(BoneIOException):
    """Configuration yaml exception.

    ``reason`` is the whole of it, for an administrator and the log. Where it
    quotes the configuration, the text of the exception only names the place.
    """

    def __init__(self, *args: object, reason: str | None = None) -> None:
        super().__init__(*args)
        self.reason = reason or str(self)

class CoverConfigurationException(BoneIOException):
    """Cover configuration exception."""

class CoverRelayException(BoneIOException):
    """Cover configuration exception."""


class RestartRequestException(BoneIOException):
    """Restart exception."""


class ModbusWriteRejected(Exception):
    """A write was refused before it reached the bus."""


class ModbusWriteFailed(Exception):
    """A write went to the bus and the device did not take it."""
