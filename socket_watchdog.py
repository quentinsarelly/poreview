"""Exit the listener when its Slack Socket Mode connection has been dead too long.

Why: on 2026-12-22 the listener lost its connection at 09:45 UTC and slack_sdk's
built-in Socket Mode client never recovered. For ~34 hours it reconnected every
10 seconds and each new connection died at once with BrokenPipeError. The
process never crashed, so Railway kept showing it "Online" and never restarted
it. Every slash command failed, while the webhook-based 9am digest kept posting
and hid the outage.

How: the client pings Slack every ping_interval (10s) and records, on the
current connection, the send time of the last ping Slack answered
(Connection.last_ping_pong_time). A healthy connection advances it every ~10s,
including right after Slack's routine ~5-hourly connection refresh. If it hasn't
advanced for MAX_SILENCE_SECONDS, the watchdog logs why and kills the process
with a non-zero exit code. Railway's ON_FAILURE restart policy then starts a
fresh one, which is exactly what fixed it by hand.

os._exit rather than sys.exit: this runs on a background thread, and sys.exit
there would only end the thread while SocketModeHandler.start() keeps the
broken process alive.
"""

import logging
import os
import threading
import time
from typing import Any, Callable

MAX_SILENCE_SECONDS = 300
CHECK_INTERVAL_SECONDS = 30
EXIT_CODE = 3

log = logging.getLogger(__name__)


class SocketWatchdog:
    def __init__(
        self,
        client: Any,
        *,
        max_silence: float = MAX_SILENCE_SECONDS,
        now: Callable[[], float] = time.time,
    ):
        # client: slack_sdk.socket_mode.builtin.SocketModeClient (handler.client).
        # Wall-clock `now`, because last_ping_pong_time is a time.time() value.
        self.client = client
        self.max_silence = max_silence
        self.now = now
        # Until the first pong, measure from startup, so a listener that never
        # manages to connect at all is restarted too.
        self.last_ok = now()

    def silence(self) -> float:
        """Seconds since Slack last answered a ping on any connection."""
        session = getattr(self.client, "current_session", None)
        pong = getattr(session, "last_ping_pong_time", None)
        if pong is not None and pong > self.last_ok:
            self.last_ok = pong
        return self.now() - self.last_ok

    def healthy(self) -> bool:
        return self.silence() <= self.max_silence


def _exit_for_restart(silence: float) -> None:
    log.error(
        "Slack Socket Mode connection has had no pong for %ds (limit %ds). "
        "Exiting with code %d so Railway restarts the listener.",
        silence, MAX_SILENCE_SECONDS, EXIT_CODE,
    )
    logging.shutdown()  # flush, so the reason above reaches the deploy log
    os._exit(EXIT_CODE)


def start(
    client: Any,
    *,
    interval: float = CHECK_INTERVAL_SECONDS,
    on_dead: Callable[[float], None] = _exit_for_restart,
) -> threading.Thread:
    """Watch `client` on a daemon thread for the life of the process."""
    watchdog = SocketWatchdog(client)

    def loop() -> None:
        while True:
            time.sleep(interval)
            try:
                silence = watchdog.silence()
            except Exception:
                # The watchdog must never be what breaks the listener.
                log.exception("Socket watchdog check failed")
                continue
            if silence > watchdog.max_silence:
                on_dead(silence)
                return

    thread = threading.Thread(target=loop, name="socket-watchdog", daemon=True)
    thread.start()
    return thread
