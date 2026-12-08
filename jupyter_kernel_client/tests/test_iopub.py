# Copyright (c) 2023-2026 Datalayer, Inc.
#
# BSD 3-Clause License

import queue
import time
from collections import deque

import pytest
from jupyter_client.manager import AsyncKernelManager, KernelManager

from jupyter_kernel_client import async_wait_for_iopub, wait_for_iopub


def _status(parent_id, state="busy"):
    return {
        "msg_type": "status",
        "header": {"msg_type": "status"},
        "parent_header": {"msg_id": parent_id},
        "content": {"execution_state": state},
    }


def _reply(parent_id):
    return {
        "msg_type": "kernel_info_reply",
        "header": {"msg_type": "kernel_info_reply"},
        "parent_header": {"msg_id": parent_id},
        "content": {},
    }


class FakeClient:
    """Scripted stand-in: ``on_info(n, msg_id)`` returns the (iopub, shell) messages
    that become readable after the n-th ``kernel_info_request`` (1-based)."""

    def __init__(self, on_info):
        self.on_info = on_info
        self.sent = []
        self.iopub = deque()
        self.shell = deque()

    def kernel_info(self):
        msg_id = f"info-{len(self.sent) + 1}"
        self.sent.append(msg_id)
        iopub, shell = self.on_info(len(self.sent), msg_id)
        self.iopub.extend(iopub)
        self.shell.extend(shell)
        return msg_id

    def _get(self, source, timeout):
        if source:
            return source.popleft()
        time.sleep(min(timeout, 0.01))
        raise queue.Empty


class FakeSyncClient(FakeClient):
    def get_iopub_msg(self, timeout=None):
        return self._get(self.iopub, timeout)

    def get_shell_msg(self, timeout=None):
        return self._get(self.shell, timeout)


class FakeAsyncClient(FakeClient):
    async def get_iopub_msg(self, timeout=None):
        return self._get(self.iopub, timeout)

    async def get_shell_msg(self, timeout=None):
        return self._get(self.shell, timeout)


def _silent_first(n_silent):
    """A kernel that drops the status of the first ``n_silent`` requests (slow joiner)."""

    def on_info(n, msg_id):
        if n <= n_silent:
            return [], [_reply(msg_id)]
        return [_status(msg_id, "busy"), _status(msg_id, "idle")], [_reply(msg_id)]

    return on_info


@pytest.fixture
def real_kernel_client():
    km = KernelManager(kernel_name="python3")
    km.start_kernel()
    client = km.client()
    client.start_channels()
    try:
        yield client
    finally:
        client.stop_channels()
        km.shutdown_kernel(now=True)


def test_sync_handshake_with_real_kernel(real_kernel_client):
    client = real_kernel_client
    wait_for_iopub(client, timeout=60)

    # Every handshake reply was consumed from the shell channel.
    with pytest.raises(queue.Empty):
        client.get_shell_msg(timeout=0.2)

    msg_id = client.execute("print('hello iopub')")
    streams = []
    while True:
        msg = client.get_iopub_msg(timeout=30)
        if msg["parent_header"].get("msg_id") != msg_id:
            continue
        if msg["msg_type"] == "stream":
            streams.append(msg["content"]["text"])
        if msg["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
            break
    assert "".join(streams) == "hello iopub\n"


async def test_async_handshake_with_real_kernel():
    km = AsyncKernelManager(kernel_name="python3")
    await km.start_kernel()
    client = km.client()
    client.start_channels()
    try:
        await async_wait_for_iopub(client, timeout=60)

        with pytest.raises(queue.Empty):
            await client.get_shell_msg(timeout=0.2)

        msg_id = client.execute("print('hello async iopub')")
        streams = []
        while True:
            msg = await client.get_iopub_msg(timeout=30)
            if msg["parent_header"].get("msg_id") != msg_id:
                continue
            if msg["msg_type"] == "stream":
                streams.append(msg["content"]["text"])
            if msg["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                break
        assert "".join(streams) == "hello async iopub\n"
    finally:
        client.stop_channels()
        await km.shutdown_kernel(now=True)


def test_sync_first_request_answered():
    client = FakeSyncClient(_silent_first(0))
    wait_for_iopub(client, timeout=5, resend_interval=0.05)
    assert client.sent == ["info-1"]
    assert not client.shell


def test_sync_resends_until_status_arrives():
    client = FakeSyncClient(_silent_first(2))
    wait_for_iopub(client, timeout=5, resend_interval=0.05)
    assert client.sent == ["info-1", "info-2", "info-3"]
    # The shell replies of all three requests were consumed.
    assert not client.shell


async def test_async_resends_until_status_arrives():
    client = FakeAsyncClient(_silent_first(2))
    await async_wait_for_iopub(client, timeout=5, resend_interval=0.05)
    assert client.sent == ["info-1", "info-2", "info-3"]
    assert not client.shell


def test_unrelated_iopub_messages_do_not_count():
    def on_info(n, msg_id):
        noise = [
            _status("someone-else"),
            {**_status(msg_id), "msg_type": "stream", "header": {"msg_type": "stream"}},
        ]
        return (noise if n == 1 else noise + [_status(msg_id)]), [_reply(msg_id)]

    client = FakeSyncClient(on_info)
    wait_for_iopub(client, timeout=5, resend_interval=0.05)
    assert client.sent == ["info-1", "info-2"]


def test_late_status_of_earlier_request_counts():
    def on_info(n, msg_id):
        # The first status only shows up after the second request was sent.
        if n == 1:
            return [], [_reply(msg_id)]
        return [_status("info-1")], [_reply(msg_id)]

    client = FakeSyncClient(on_info)
    wait_for_iopub(client, timeout=5, resend_interval=0.05)
    assert client.sent == ["info-1", "info-2"]
    assert not client.shell


def test_sync_timeout_when_iopub_never_answers():
    client = FakeSyncClient(_silent_first(10**9))
    start = time.monotonic()
    with pytest.raises(TimeoutError, match="no status message"):
        wait_for_iopub(client, timeout=0.2, resend_interval=0.05)
    assert time.monotonic() - start < 2
    assert len(client.sent) > 1


async def test_async_timeout_when_iopub_never_answers():
    client = FakeAsyncClient(_silent_first(10**9))
    with pytest.raises(TimeoutError, match="no status message"):
        await async_wait_for_iopub(client, timeout=0.2, resend_interval=0.05)
    assert len(client.sent) > 1


def test_timeout_when_shell_reply_never_arrives():
    def on_info(n, msg_id):
        return [_status(msg_id)], []

    client = FakeSyncClient(on_info)
    with pytest.raises(TimeoutError, match="no kernel_info_reply"):
        wait_for_iopub(client, timeout=0.2, resend_interval=0.05)


def test_wrong_client_flavor_is_rejected():
    with pytest.raises(TypeError, match="async_wait_for_iopub"):
        wait_for_iopub(FakeAsyncClient(_silent_first(0)))


async def test_async_function_rejects_sync_client():
    with pytest.raises(TypeError, match="wait_for_iopub"):
        await async_wait_for_iopub(FakeSyncClient(_silent_first(0)))


@pytest.mark.parametrize(("timeout", "interval"), [(-1, 0.5), (1, 0)])
def test_invalid_arguments(timeout, interval):
    with pytest.raises(ValueError):
        wait_for_iopub(FakeSyncClient(_silent_first(0)), timeout=timeout, resend_interval=interval)
