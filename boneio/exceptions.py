"""BoneIO Errors"""

from __future__ import annotations

from collections.abc import Iterable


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
    quotes the configuration, the text of the exception only names the place;
    a traceback, which goes to the log, has both.
    """

    def __init__(self, *args: object, reason: str | None = None) -> None:
        super().__init__(*args)
        self.reason = reason or str(self)
        if self.reason != str(self):
            self.add_note(self.reason)


#: What a reader is told in place of a text nobody checked for what it quotes.
HIDDEN = "it could not be set up, for a reason only an administrator is shown"


class Reason(str):
    """Why something is not applied, as an administrator reads it.

    ``for_readers`` is what a read-only account and an API key get. It is
    settled where the reason is made, by what the text is made of, and never
    by looking for a secret in it: whoever writes the configuration could try
    values out that way.

    A text written here, of fixed words, ids and fields a reader may read, is
    the same for both. It quotes no secret and nothing of an alarm panel but
    its id. Any other text is given with its own ``for_readers``.
    ``restart``: nothing is wrong with the entry, it waits for a restart.
    ``parts``: the reasons a list of them is made of, else only this one.
    ``lacks``: ids of the outputs it is only for want of, none when it follows
    from what is told beside it; None for a fault of the entry itself.
    ``fault``: what of config.yaml is left out, as the panel shows it (see
    ``config.at_start``). ``instead``: what a start would leave out of this
    entry, which a reload lets go on as it was.
    """

    for_readers: str
    restart: bool
    parts: tuple[Reason, ...]
    lacks: frozenset[str] | None
    fault: dict[str, str] | None
    instead: tuple[Reason, ...] = ()

    def __new__(
        cls, text: str, for_readers: str | None = None, restart: bool = False, lacks: Iterable[str] | None = None,
        fault: dict[str, str] | None = None,
    ) -> Reason:
        reason = super().__new__(cls, text)
        reason.for_readers = text if for_readers is None else for_readers
        reason.restart = restart
        reason.lacks = None if lacks is None else frozenset(lacks)
        reason.parts = (reason,)
        reason.fault = fault
        return reason

    def told(self) -> Reason:
        """The reason for a reader."""
        return Reason(self.for_readers, restart=self.restart)


#: Why a section that only a restart applies is not applied.
NEEDS_RESTART = Reason("no reload applies this section; it waits for a restart of the controller", restart=True)


#: Why a section is not applied that was to be reloaded while the files did not load, once they do.
NOT_RELOADED_SINCE = Reason("the configuration files did not load when it was to be reloaded; they load now, but it "
                            "was not reloaded since: save it again")


def as_reason(text: str) -> Reason:
    """``text`` as a reason; one that is not a :class:`Reason` is hidden from readers."""
    return text if isinstance(text, Reason) else Reason(text, HIDDEN)


def joined(reasons: Iterable[str], of: str = "") -> Reason:
    """The reasons as one, said of the entry ``of`` when it is given."""
    known = [as_reason(reason) for reason in reasons]
    start = f"{of}: " if of else ""
    reason = Reason(
        start + "; ".join(known),
        start + "; ".join(reason.for_readers for reason in known),
        restart=bool(known) and all(reason.restart for reason in known),
        lacks=None if any(reason.lacks is None for reason in known) else set().union(*(r.lacks for r in known)),
    )
    if not of:
        reason.parts = tuple(part for one in known for part in one.parts)
    return reason


class NotApplied(ValueError):
    """An entry of the configuration cannot work, in words a reader may read (see :class:`Reason`)."""

    def __init__(self, text: str, restart: bool = False, lacks: Iterable[str] | None = None) -> None:
        super().__init__(text)
        self.reason = Reason(text, restart=restart, lacks=lacks)


class StartErrors(list[str]):
    """The reasons of what a start goes on without; any other failure ends the start, as it does without a list."""


#: Reasons by the section to put right and by the reload that looks at it again.
FailedAtStart = dict[tuple[str, str], StartErrors]


def goes_on(err: Exception, errors: list[str] | None) -> bool:
    """Whether what collects ``errors`` goes on after ``err``: a reload always, a start without an entry that cannot work."""
    return errors is not None and (not isinstance(errors, StartErrors) or isinstance(err, NotApplied))


class EntriesFailed(RuntimeError):
    """A reload is done with all that can work; ``reason`` names the entries that cannot."""

    def __init__(self, errors: Iterable[str]) -> None:
        self.reason = joined(errors)
        super().__init__(str(self.reason))


class ReloadFailed(EntriesFailed):
    """As :class:`EntriesFailed`, for a reload that rebuilds more than one section.

    ``failed`` holds the reasons by the section to put right and by the
    reload that looks at it again.
    """

    def __init__(self, failed: dict[tuple[str, str], Reason]) -> None:
        super().__init__(failed.values())
        self.failed = failed


def raise_failed(found: dict[tuple[str, str], Iterable[str]]) -> None:
    """Raise :class:`ReloadFailed` for the reasons in ``found``; nothing when there is none."""
    failed = {where: joined(reasons) for where, errors in found.items() if (reasons := list(errors))}
    if failed:
        raise ReloadFailed(failed)


def reason_of(err: Exception, of: str = "") -> Reason:
    """Why ``err`` was raised, said of the entry ``of``.

    The text of an exception not made here may quote anything: a reader is
    told only that there is one.
    """
    if isinstance(err, (NotApplied, EntriesFailed)):
        return joined([err.reason], of)
    if isinstance(err, ConfigurationException):  # its text names the place only
        return joined([Reason(err.reason, str(err))], of)
    text = str(err) or type(err).__name__
    return joined([f"missing {text}" if isinstance(err, KeyError) and err.args else text], of)


class CoverConfigurationException(BoneIOException, NotApplied):
    """Cover configuration exception."""

class CoverRelayException(BoneIOException):
    """Cover configuration exception."""


class RestartRequestException(BoneIOException):
    """Restart exception."""


class ModbusWriteRejected(Exception):
    """A write was refused before it reached the bus."""


class ModbusWriteFailed(Exception):
    """A write went to the bus and the device did not take it."""
