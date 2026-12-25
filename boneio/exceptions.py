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


def reason_of(err: Exception) -> str:
    """The text of an exception, never empty and not just the name of a missing key."""
    text = str(err)
    if not text:
        return type(err).__name__
    return f"missing {text}" if isinstance(err, KeyError) else text


class ReloadFailed(RuntimeError):
    """What a reload of the configuration could not apply; the rest of it is live.

    ``failed`` holds the reason by the section to put right, for a reload
    that rebuilds more than the section it was asked for.
    """

    def __init__(self, failed: dict[str, str]) -> None:
        super().__init__("; ".join(failed.values()))
        self.failed = failed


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
