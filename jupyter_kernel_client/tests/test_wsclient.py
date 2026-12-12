# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

import queue
import threading
import time
from threading import Event, Timer
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from jupyter_kernel_client import KernelState, wsclient
from jupyter_kernel_client.tests.test_wsclient_exit import _HoldingWebSocketServer
from jupyter_kernel_client.wsclient import KernelWebSocketClient


def test_status_message_updates_kernel_state(monkeypatch):
    client = KernelWebSocketClient(endpoint="ws://example.test")
    message = {
        "channel": "iopub",
        "msg_type": "status",
        "content": {"execution_state": "busy"},
    }
    monkeypatch.setattr(wsclient, "deserialize_msg_from_ws_default", lambda _: message)

    client._on_message(Mock(), b"message")

    assert client.state is KernelState.BUSY
    assert client._iopub_msg_queue.get_nowait() == message


def test_wait_for_state_and_state_change():
    client = KernelWebSocketClient(endpoint="ws://example.test")
    busy = Timer(0.01, client.set_state, args=(KernelState.BUSY,))
    idle = Timer(0.02, client.set_state, args=(KernelState.IDLE,))
    busy.start()
    idle.start()

    assert client.wait_for_state_change(timeout=1) is KernelState.BUSY
    assert client.wait_for_state(KernelState.IDLE, timeout=1) is KernelState.IDLE

    busy.join()
    idle.join()


def test_wait_for_state_times_out():
    client = KernelWebSocketClient(endpoint="ws://example.test")

    with pytest.raises(TimeoutError, match="did not reach state idle"):
        client.wait_for_state("idle", timeout=0)


def test_execute_interactive_raises_when_output_wait_times_out(monkeypatch):
    client = KernelWebSocketClient(endpoint="ws://example.test")
    client.connection_ready.set()
    client._iopub_channel = Mock()
    client._iopub_channel.is_alive.return_value = True
    client._iopub_channel.msg_ready.return_value = False
    client._iopub_channel.get_msg.side_effect = queue.Empty
    client._message_received = Mock()
    client._message_received.wait.return_value = False
    monkeypatch.setattr(client, "execute", Mock(return_value="message-id"))
    monkeypatch.setattr(wsclient.time, "monotonic", Mock(side_effect=(0.0, 0.05)))

    with pytest.raises(TimeoutError, match="Timeout waiting for output"):
        client.execute_interactive("pass", allow_stdin=False, timeout=0.1)

    client._message_received.wait.assert_called_once_with(timeout=pytest.approx(0.05))


def test_execute_interactive_does_not_lose_message_arriving_before_event_clear(monkeypatch):
    client = KernelWebSocketClient(endpoint="ws://example.test")
    client.connection_ready.set()
    client._message_received = Event()

    idle_message = {
        "parent_header": {"msg_id": "message-id"},
        "header": {"msg_type": "status"},
        "content": {"execution_state": "idle"},
    }
    messages = queue.Queue()
    ready_checks = 0

    def message_ready():
        nonlocal ready_checks
        ready_checks += 1
        if ready_checks == 2:
            # Simulate the websocket thread queueing a message after this
            # readiness check observed an empty queue but before Event.clear().
            was_ready = not messages.empty()
            messages.put(idle_message)
            client._message_received.set()
            return was_ready
        return not messages.empty()

    def execute(*args, **kwargs):
        client._message_received.set()
        return "message-id"

    client._iopub_channel = Mock()
    client._iopub_channel.is_alive.return_value = True
    client._iopub_channel.msg_ready.side_effect = message_ready
    client._iopub_channel.get_msg.side_effect = lambda timeout=0: messages.get_nowait()
    monkeypatch.setattr(client, "execute", execute)
    monkeypatch.setattr(client, "_recv_reply", Mock(return_value={"status": "ok"}))

    reply = client.execute_interactive("pass", allow_stdin=False, timeout=0.01, output_hook=Mock())

    assert reply == {"status": "ok"}
    assert messages.empty()


def test_start_channels_appends_extra_query_params_without_overriding_reserved(monkeypatch):
    captured: dict[str, object] = {}

    class DummySocket:
        def __init__(self, *args, **kwargs):
            captured["url"] = args[0]
            captured["header"] = kwargs.get("header")

        def close(self):
            return None

    class DummyThread:
        def __init__(self, *args, **kwargs):
            self._target = kwargs.get("target")

        def start(self):
            return None

        def is_alive(self):
            return False

        def join(self, timeout=None):
            return None

    monkeypatch.setattr(wsclient.websocket, "WebSocketApp", DummySocket)
    monkeypatch.setattr(wsclient, "Thread", DummyThread)

    client = KernelWebSocketClient(
        endpoint="ws://example.test/api/kernels/kernel-1/channels",
        token="real-token",
        timeout=0,
        extra_params={
            "runtime-proxy-token": "proxy-token",
            "token": "ignored-token",
            "session_id": "ignored-session",
        },
    )

    client.start_channels(shell=False, iopub=False, stdin=False, hb=False, control=False)

    parsed = parse_qs(urlparse(captured["url"]).query)
    assert parsed["token"] == ["real-token"]
    assert parsed["session_id"] == [client.session.session]
    assert parsed["runtime-proxy-token"] == ["proxy-token"]


def test_start_channels_ignores_reserved_extra_token_when_kernel_token_is_none(monkeypatch):
    captured: dict[str, object] = {}

    class DummySocket:
        def __init__(self, *args, **kwargs):
            captured["url"] = args[0]

        def close(self):
            return None

    class DummyThread:
        def __init__(self, *args, **kwargs):
            self._target = kwargs.get("target")

        def start(self):
            return None

        def is_alive(self):
            return False

        def join(self, timeout=None):
            return None

    monkeypatch.setattr(wsclient.websocket, "WebSocketApp", DummySocket)
    monkeypatch.setattr(wsclient, "Thread", DummyThread)

    client = KernelWebSocketClient(
        endpoint="ws://example.test/api/kernels/kernel-1/channels",
        token=None,
        timeout=0,
        extra_params={"token": "ignored-token", "extra": "x"},
    )

    client.start_channels(shell=False, iopub=False, stdin=False, hb=False, control=False)

    parsed = parse_qs(urlparse(captured["url"]).query)
    assert "token" not in parsed
    assert parsed["extra"] == ["x"]


def test_wait_for_ready_heartbeat_float_timeout(monkeypatch):
    client = KernelWebSocketClient(endpoint="ws://example.test")
    monkeypatch.setattr(client, "is_alive", Mock(return_value=False))

    with pytest.raises(RuntimeError, match=r"heartbeats in 0\.3 seconds"):
        client.wait_for_ready(timeout=0.3)


def test_wait_for_ready_kernel_info_float_timeout(monkeypatch):
    client = KernelWebSocketClient(endpoint="ws://example.test")
    monkeypatch.setattr(client, "is_alive", Mock(return_value=True))
    monkeypatch.setattr(client, "kernel_info", Mock(return_value="message-id"))

    def empty_after_pause(timeout=1):
        time.sleep(0.05)
        raise queue.Empty

    client._shell_channel = Mock()
    client._shell_channel.get_msg.side_effect = empty_after_pause

    with pytest.raises(TimeoutError, match=r"respond in 0\.5 seconds"):
        client.wait_for_ready(timeout=0.5)


def test_execute_interactive_returns_when_connection_is_lost():
    server = _HoldingWebSocketServer()
    client = KernelWebSocketClient(endpoint=server.endpoint, timeout=5)
    client.start_channels()
    assert client.connection_ready.is_set()
    box = {}

    def run():
        try:
            client.execute_interactive("1+1", timeout=None)
            box["result"] = "returned"
        except BaseException as exc:  # noqa: BLE001
            box["result"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    time.sleep(1.0)
    server.close()  # the server drops the connection
    thread.join(10)

    assert not thread.is_alive(), "execute_interactive blocks forever after the websocket closed"
    assert isinstance(box["result"], RuntimeError)
    assert "Connection was lost" in str(box["result"])
