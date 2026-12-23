import threading
from types import SimpleNamespace

import socket_watchdog
from socket_watchdog import SocketWatchdog


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def session(pong):
    return SimpleNamespace(last_ping_pong_time=pong)


def test_healthy_while_pongs_keep_arriving():
    clock = Clock()
    client = SimpleNamespace(current_session=session(None))
    dog = SocketWatchdog(client, max_silence=300, now=clock)
    for _ in range(100):  # ~17 minutes of normal 10s ping-pongs
        clock.t += 10
        client.current_session = session(clock.t - 1)
        assert dog.healthy()


def test_routine_connection_refresh_is_not_an_outage():
    clock = Clock()
    client = SimpleNamespace(current_session=session(clock.t))
    dog = SocketWatchdog(client, max_silence=300, now=clock)
    clock.t += 5
    client.current_session = session(None)  # fresh connection, no pong yet
    assert dog.healthy()
    clock.t += 10
    client.current_session.last_ping_pong_time = clock.t - 1
    assert dog.healthy()


def test_reconnect_loop_with_no_pongs_trips_after_limit():
    # The 2026-12-22 failure: a new session every 10s, none ever answered.
    clock = Clock()
    client = SimpleNamespace(current_session=session(clock.t))
    dog = SocketWatchdog(client, max_silence=300, now=clock)
    for _ in range(29):
        clock.t += 10
        client.current_session = session(None)
        assert dog.healthy()
    clock.t += 20
    client.current_session = session(None)
    assert not dog.healthy()
    assert dog.silence() == 310


def test_never_connecting_trips_too():
    clock = Clock()
    dog = SocketWatchdog(SimpleNamespace(current_session=None), max_silence=300, now=clock)
    clock.t += 299
    assert dog.healthy()
    clock.t += 2
    assert not dog.healthy()


def test_start_calls_on_dead_once_limit_is_passed(monkeypatch):
    tripped = threading.Event()
    seen = []

    def on_dead(silence):
        seen.append(silence)
        tripped.set()

    # A session that never answers: silence grows past the 0s limit at once.
    client = SimpleNamespace(current_session=session(None))
    monkeypatch.setattr(
        socket_watchdog, "SocketWatchdog",
        lambda c: SocketWatchdog(c, max_silence=0),
    )
    thread = socket_watchdog.start(client, interval=0.01, on_dead=on_dead)
    assert tripped.wait(2)
    thread.join(2)
    assert not thread.is_alive()
    assert len(seen) == 1 and seen[0] > 0


def test_slack_sdk_still_exposes_the_attributes_we_read():
    # If a slack_sdk upgrade renames these, the watchdog would silently see
    # "no pong" forever and restart a healthy listener every 5 minutes.
    from slack_sdk.socket_mode.builtin.client import SocketModeClient
    from slack_sdk.socket_mode.builtin.connection import Connection

    client = SocketModeClient(app_token="xapp-test", auto_reconnect_enabled=False)
    try:
        assert hasattr(client, "current_session")
    finally:
        client.close()
    conn = Connection(url="wss://example.invalid", logger=client.logger)
    assert hasattr(conn, "last_ping_pong_time")
