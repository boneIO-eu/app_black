"""What the panel's address answers when neither the panel nor recovery can.

Plain standard library and nothing of the web stack: this is for a device with
no account, a recovery that fails, a package left half installed, a start that
hangs. Imported only once something has failed; a start that works never pays
for it.

It answers to anybody on the network, so it tells only what gives nothing away:
what kind of failure, the file and the line, the class of the exception, the
version, when the next try is and what to do. The message of an exception may
quote a password; that takes a login in recovery, or the log.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import socketserver
import threading
import time
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from boneio.core.recovery import CRASH_LOOP_THRESHOLD, RecoveryReason, StartupFailures, WebSettings
from boneio.version import __version__

_LOGGER = logging.getLogger(__name__)

#: How long a controller that cannot serve the panel waits before systemd gets
#: to try again. Exiting at once would restart every RestartSec (1 s), and with
#: nobody able to sign in there is nobody to give recovery's ten minutes to. A
#: minute keeps a transient cause - a bus udev had not handed over yet on the
#: first boot - down to one more attempt, and a persistent one to a start and a
#: traceback in the journal per cycle rather than one every few seconds.
#: Waiting here needs no change to the systemd unit.
REFUSED_RETRY_SECONDS = 60

#: On every answer about a failure, this page's and recovery's. A panel stored
#: in the browser learns by it that the controller has something else to show,
#: and the page that it has changed.
HEADER = "X-BoneIO-Failure"

#: A client that says nothing for this long is let go.
_CLIENT_SECONDS = 5

#: How many are answered at the same time; the rest is let go at once. Each has
#: a thread, and the outputs may be working in this process.
MAX_CLIENTS = 20

_TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "config": "boneIO did not start: error in the configuration",
        "crash": "boneIO did not start: it stopped with an error",
        "package": "boneIO did not start: the program is damaged",
        "hang": "boneIO did not finish starting",
        "web": "The panel does not work",
        "trying": "boneIO is starting again after an error",
        "do_config": "Correct this place in the configuration over SSH. boneIO tries again by itself. "
        "The outputs are not controlled until it starts.",
        "do_crash": "boneIO tries again by itself. The full message is in the log; over SSH: "
        "<code>journalctl -u boneio -n 200</code>",
        "do_trying": "It is under way, and the panel opens by itself if it works this time.",
        "do_recovery": "The recovery panel opens here by itself in a moment. An administrator signs in there "
        "to see the whole message and to correct the configuration.",
        "do_package": "A part of the program is missing or damaged, for example after an interrupted update. "
        "Install this version again over SSH: <code>{pip}</code> and then <code>sudo systemctl restart boneio</code>",
        "do_hang": "The controller has been starting for much longer than it should. Outputs that work are left alone. "
        "Where it stands is in the log; over SSH: <code>journalctl -u boneio -n 200</code>. "
        "To start it again: <code>sudo systemctl restart boneio</code>",
        "do_web": "Outputs, inputs and automations work. The panel is started again by itself.",
        "do_web_package": "Outputs, inputs and automations work. A part of the panel is missing or damaged, for example "
        "after an interrupted update. Install this version again over SSH: <code>{pip}</code> "
        "and then <code>sudo systemctl restart boneio</code>",
        "where": "Place",
        "error": "Error",
        "attempt": "Try",
        "attempt_of": "{attempt} of {attempts}",
        "retry_in": "Next try",
        "retry_in_s": "in {seconds} s",
        "version": "Version",
    },
    "pl": {
        "config": "boneIO nie uruchomiło się: błąd w konfiguracji",
        "crash": "boneIO nie uruchomiło się: zatrzymał je błąd",
        "package": "boneIO nie uruchomiło się: program jest uszkodzony",
        "hang": "boneIO nie dokończyło uruchamiania",
        "web": "Panel nie działa",
        "trying": "boneIO uruchamia się ponownie po błędzie",
        "do_config": "Popraw to miejsce w konfiguracji przez SSH. boneIO samo spróbuje ponownie. "
        "Do tego czasu wyjścia nie są sterowane.",
        "do_crash": "boneIO samo spróbuje ponownie. Pełny komunikat jest w logu; przez SSH: "
        "<code>journalctl -u boneio -n 200</code>",
        "do_trying": "Trwa kolejna próba; jeśli się uda, panel otworzy się sam.",
        "do_recovery": "Za chwilę sam otworzy się tu panel awaryjny. Administrator po zalogowaniu "
        "zobaczy w nim cały komunikat i poprawi konfigurację.",
        "do_package": "Brakuje części programu albo jest uszkodzona, na przykład po przerwanej aktualizacji. "
        "Zainstaluj tę wersję ponownie przez SSH: <code>{pip}</code>, a potem <code>sudo systemctl restart boneio</code>",
        "do_hang": "Sterownik uruchamia się dużo dłużej, niż powinien. Wyjścia, które działają, zostają bez zmian. "
        "Miejsce, w którym stoi, jest w logu; przez SSH: <code>journalctl -u boneio -n 200</code>. "
        "Aby uruchomić go ponownie: <code>sudo systemctl restart boneio</code>",
        "do_web": "Wyjścia, wejścia i automatyka działają. Panel sam uruchomi się ponownie.",
        "do_web_package": "Wyjścia, wejścia i automatyka działają. Brakuje części panelu albo jest uszkodzona, "
        "na przykład po przerwanej aktualizacji. Zainstaluj tę wersję ponownie przez SSH: <code>{pip}</code>, "
        "a potem <code>sudo systemctl restart boneio</code>",
        "where": "Miejsce",
        "error": "Błąd",
        "attempt": "Próba",
        "attempt_of": "{attempt} z {attempts}",
        "retry_in": "Następna próba",
        "retry_in_s": "za {seconds} s",
        "version": "Wersja",
    },
}

# Reloads only once the controller answers something else, so that nobody
# reading, or being read to, is interrupted, and a moment without any answer
# does not end in the browser's own error page.
_SCRIPT = """
var state = document.documentElement.getAttribute("data-state");
setInterval(function () {
  var left = document.getElementById("left");
  if (left) left.textContent = Math.max(0, left.textContent - 5);
  fetch(location.href, {cache: "no-store"}).then(function (answer) {
    if (answer.headers.get("X-BoneIO-Failure") !== state) location.reload();
  }, function () {});
}, 5000);
"""

_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    f"script-src 'sha256-{base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()}'"
)

_STYLE = """
body {margin:0;min-height:100vh;display:grid;place-items:center;
background:#1a1a2e;color:#e0e0e0;font:1rem/1.5 system-ui,sans-serif}
main {padding:1.5rem;max-width:38rem;box-sizing:border-box;width:100%}
h1 {font-size:1.6rem;line-height:1.3} p {color:#c0c0cc;font-size:1.1rem}
dl {display:grid;grid-template-columns:auto 1fr;gap:.4rem 1.25rem;margin:1.5rem 0 0;
border-top:.25rem solid #e94560;padding-top:1rem}
dt {color:#a0a0b0} dd {margin:0;overflow-wrap:anywhere} code {color:#fff;overflow-wrap:anywhere}
"""


@dataclass(frozen=True)
class Failure:
    """What of a failure may be told without a login.

    Attributes:
        kind: ``config``, ``crash``, ``package``, ``hang`` or ``web``.
        where: File and line of a configuration.
        error: Class of the exception.
        damaged: A part of the installed program is missing or damaged.
        trying: The next start is going on.
        attempt: Which one in a row that is, out of
            :data:`~boneio.core.recovery.CRASH_LOOP_THRESHOLD`, when they count.
        retry_at: When the next try is, on the monotonic clock.
        recovery: Recovery is being brought up in this page's place.
    """

    kind: str
    where: str | None = None
    error: str | None = None
    damaged: bool = False
    trying: bool = False
    attempt: int | None = None
    retry_at: float | None = None
    recovery: bool = False

    @classmethod
    def of(
        cls, reason: RecoveryReason, *, trying: bool = False, retry_in: float | None = None, recovery: bool = False
    ) -> Failure:
        """The part of a reason that quotes nothing.

        Args:
            reason: Why the start failed, or the panel.
            trying: The next start is going on already.
            retry_in: Seconds until the next try.
            recovery: Recovery follows here.
        """
        where = Path(reason.file).name if reason.file else None
        return cls(
            kind="package" if reason.kind == "crash" and reason.damaged else reason.kind,
            where=f"{where}:{reason.line}" if where and reason.line else where,
            error=reason.error,
            damaged=reason.damaged,
            trying=trying,
            attempt=min(reason.failures + 1, CRASH_LOOP_THRESHOLD) if trying and reason.failures else None,
            retry_at=None if retry_in is None else time.monotonic() + retry_in,
            recovery=recovery,
        )

    @property
    def retry_in(self) -> int | None:
        """Seconds left until the next try."""
        return None if self.retry_at is None else max(0, round(self.retry_at - time.monotonic()))

    @property
    def state(self) -> str:
        """Another one for each failure somebody would want to see anew; the value of :data:`HEADER`."""
        told = (self.where, self.error, self.trying, self.attempt, self.retry_at, self.recovery)
        return f"{self.kind}-{hashlib.sha256(repr(told).encode()).hexdigest()[:8]}"

    def to_dict(self) -> dict[str, Any]:
        """For a client that is no browser, and for the panel."""
        return {
            "kind": self.kind,
            "where": self.where,
            "error": self.error,
            "attempt": self.attempt,
            "attempts": CRASH_LOOP_THRESHOLD,
            "retry_in": self.retry_in,
            "version": __version__,
        }


def language(accept: str | None) -> str:
    """The first of our languages an Accept-Language header names, else English."""
    for tag in (accept or "").lower().split(","):
        code = tag.split(";")[0].strip().split("-")[0]
        if code in _TEXTS:
            return code
    return "en"


def title(failure: Failure, lang: str) -> str:
    """One line saying what happened."""
    return _TEXTS[lang]["trying" if failure.trying else failure.kind]


def facts(failure: Failure, lang: str) -> str:
    """What is known, as an HTML description list."""
    text = _TEXTS[lang]
    rows = [(text["where"], failure.where), (text["error"], failure.error)]
    if failure.attempt:
        rows.append((text["attempt"], text["attempt_of"].format(attempt=failure.attempt, attempts=CRASH_LOOP_THRESHOLD)))
    rows.append((text["version"], __version__))
    items = "".join(f"<dt>{escape(name)}</dt><dd>{escape(value)}</dd>" for name, value in rows if value)
    if failure.retry_in is not None:
        left = text["retry_in_s"].format(seconds=f'<span id="left">{failure.retry_in}</span>')
        items += f"<dt>{text['retry_in']}</dt><dd>{left}</dd>"
    return f"<dl>{items}</dl>"


def render(failure: Failure, lang: str) -> str:
    """The whole page."""
    what_to_do = f"do_{failure.kind}"
    if failure.trying:
        what_to_do = "do_trying"
    elif failure.recovery:
        what_to_do = "do_recovery"
    elif failure.kind == "web" and failure.damaged:
        what_to_do = "do_web_package"
    pip = f"~/boneio/venv/bin/pip install --force-reinstall boneio=={escape(__version__)}"
    heading = title(failure, lang)
    return f"""<!doctype html>
<html lang="{lang}" data-state="{failure.state}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<noscript><meta http-equiv="refresh" content="15"></noscript>
<title>{heading}</title><style>{_STYLE}</style></head>
<body><main><h1>{heading}</h1>
<p>{_TEXTS[lang][what_to_do].format(pip=pip)}</p>
{facts(failure, lang)}</main>
<script>{_SCRIPT}</script></body></html>"""


def for_display(reason: RecoveryReason) -> tuple[str, str]:
    """A title and a short text for the display of the controller."""
    failure = Failure.of(reason)
    if failure.kind == "config":
        return "Config error", failure.where or "config.yaml"
    if failure.kind == "package":
        return "Program damaged", str(failure.error)
    if failure.kind == "hang":
        return "Start hangs", "Not finished in time. See the log."
    if failure.kind == "web":
        return "Panel not working", str(failure.error)
    return "Start failed", failure.error or "Crash"


def address(web: WebSettings) -> str | None:
    """Where the panel is looked for, None when that is not known."""
    try:
        from boneio.core.system import get_network_info

        return web.panel_url((get_network_info() or {}).get("ip"))
    except Exception:  # noqa: BLE001 - the address is a nicety
        return None


class _Handler(BaseHTTPRequestHandler):
    timeout = _CLIENT_SECONDS

    def __getattr__(self, name: str) -> Any:
        # Every method gets the same answer.
        if name.startswith("do_"):
            return self._answer
        raise AttributeError(name)

    def _answer(self) -> None:
        failure = _failure
        if failure is None:  # taken down while this client was being answered
            self.close_connection = True
            return
        if self.path.startswith("/api/"):
            kind = "application/json"
            body = json.dumps({"detail": title(failure, "en"), "failure": failure.to_dict()})
        else:
            kind = "text/html; charset=utf-8"
            body = render(failure, language(self.headers.get("Accept-Language")))
        data = body.encode()
        self.send_response(503)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Retry-After", "5")
        self.send_header("Connection", "close")
        self.send_header(HEADER, failure.state)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def version_string(self) -> str:
        """Without Python and its version."""
        return "boneIO"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
        """Not to the log: it asks every few seconds."""


class _Server(socketserver.ThreadingTCPServer):
    # Not http.server's: that one looks its own name up in the DNS as it binds.
    allow_reuse_address = True
    daemon_threads = True
    _places = threading.BoundedSemaphore(MAX_CLIENTS)  # of all addresses together

    def process_request(self, request: Any, client_address: Any) -> None:
        """Answer in a thread, while there is a place."""
        if not self._places.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._places.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        """The place is free again however the answer ends."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._places.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that left in the middle is no news."""


_lock = threading.Lock()
_servers: list[_Server] = []
_failure: Failure | None = None


def _addresses(web: WebSettings) -> list[str]:
    """Where to listen, by the rule the panel has. Never on more than it would."""
    try:
        from boneio.webui.bind import immediate_binds

        return [bind.rsplit(":", 1)[0] for bind in immediate_binds(web.expose, web.port)]
    except Exception:  # noqa: BLE001 - it needs a package that may be the one missing
        return ["127.0.0.1"] if web.expose == "proxy" else ["0.0.0.0"]


def show(web: WebSettings, reason: RecoveryReason, **more: Any) -> bool:
    """Answer at the panel's address with this failure until :func:`hide`.

    Args:
        web: How the panel listens; nothing is served when it is off.
        reason: What failed.
        more: See :meth:`Failure.of`.

    Returns:
        Whether it answers. It cannot when something else has the port.
    """
    global _failure
    if not web.enabled:
        return False
    with _lock:
        _failure = Failure.of(reason, **more)
        if _servers:
            return True
        for host in _addresses(web):
            try:
                server = _Server((host, web.port), _Handler)
            except (OSError, OverflowError) as err:
                _LOGGER.warning("The page saying what failed cannot answer on %s:%s: %s", host, web.port, err)
                continue
            _servers.append(server)
            threading.Thread(target=server.serve_forever, args=(0.2,), name="failure-page", daemon=True).start()
        return bool(_servers)


def hide() -> None:
    """Give the port back. Clients still connected do not keep it."""
    global _failure
    with _lock:
        for server in _servers:
            server.shutdown()
            server.server_close()
        _servers.clear()
        _failure = None


def is_service() -> bool:
    return bool(os.environ.get("INVOCATION_ID"))


def retry_later(
    config_file: str,
    reason: RecoveryReason,
    web: WebSettings,
    *,
    normal_start: bool = True,
) -> int:
    """Nobody can sign in here: say why the start failed, then let it be tried again.

    Refusing used to end the process with exit code 1 and nothing else. With
    the crash count still at the threshold, systemd's next start came
    straight back here, refused again, and so on for good: a fresh controller
    whose bus udev had not handed over in time sat in that loop behind a
    black screen until somebody deleted startup_failures.json by hand.

    So the next start is made a normal one, as leaving recovery would, and
    the reason goes to the three places anybody can see it: the panel's
    address, the display and the journal.

    Args:
        config_file: The config.yaml boneIO was started with.
        reason: Why it could not start.
        web: How the panel would listen.
        normal_start: False when the next start should offer recovery again
            instead of driving the outputs.

    Returns:
        The process exit code, 1: systemd starts boneIO again (Restart=always).
    """
    service = is_service()
    where = f" ({reason.file}:{reason.line})" if reason.file and reason.line else ""
    retry = f"trying again in {REFUSED_RETRY_SECONDS} s" if service else "run boneIO again once it is fixed"
    _LOGGER.error(
        "boneIO could not start (%s): %s%s - %s.",
        "configuration error" if reason.kind == "config" else f"crash, {reason.failures} in a row",
        reason.message,
        where,
        retry,
    )

    served = service and show(web, reason, retry_in=REFUSED_RETRY_SECONDS)
    with contextlib.suppress(Exception):  # no display is no reason to fail
        from boneio.hardware.display.early_oled import draw_recovery, keep_on_exit

        note = f"Retrying in {REFUSED_RETRY_SECONDS} s. " if service else ""
        place = f"{Failure.of(reason).where}: " if reason.line else ""
        # The retry note first: draw_recovery cuts what does not fit, and a
        # long error must not push it off the screen.
        draw_recovery(
            title=for_display(reason)[0],
            message=f"{note}{place}{reason.message}",
            url=address(web) if served else None,
        )
        keep_on_exit()

    # Before the wait, so a restart by hand in the meantime gets a normal
    # start too.
    if normal_start:
        StartupFailures(config_file).allow_one_retry()
    if service:
        time.sleep(REFUSED_RETRY_SECONDS)
        hide()
    return 1
