# Copyright (c) 2023-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Wait until a ZMQ kernel client is subscribed to the kernel's IOPub channel.

IOPub is a PUB/SUB pair and ZMQ drops whatever the publisher sends before a new
subscriber's subscription has reached it (the "slow joiner"). A
``jupyter_client`` client that has just called ``start_channels()`` against a
fresh kernel can therefore send an ``execute_request`` and lose its outputs,
although the ``execute_reply`` still arrives on the shell channel.

:func:`wait_for_iopub` and :func:`async_wait_for_iopub` close that gap with the
handshake ``jupyter_server`` uses to *nudge* a new connection: send a
``kernel_info_request`` and wait for the ``status`` message the kernel publishes
for it. Receiving that message proves the subscription is live.

The websocket clients of this package (:class:`KernelWebSocketClient`) have no
ZMQ socket of their own: the Jupyter Server holds the subscription and nudges it
when the websocket opens. They do not need this handshake; use
``wait_for_ready()`` on them.
"""

from __future__ import annotations

import inspect
import queue
import time
import typing as t

__all__ = ["async_wait_for_iopub", "wait_for_iopub"]

DEFAULT_TIMEOUT = 60.0
DEFAULT_RESEND_INTERVAL = 0.5


class _Handshake:
    """Bookkeeping shared by the sync and async loops (no I/O)."""

    def __init__(self, timeout: float, resend_interval: float) -> None:
        if timeout < 0:
            raise ValueError("timeout must not be negative.")
        if resend_interval <= 0:
            raise ValueError("resend_interval must be positive.")
        self.resend_interval = resend_interval
        self.deadline = time.monotonic() + timeout
        self.timeout = timeout
        #: Requests whose shell reply has not been consumed yet.
        self.pending: set[str] = set()
        #: Every kernel_info_request sent; a late status for an earlier one still counts.
        self.sent: set[str] = set()
        self.subscribed = False

    def sent_request(self, msg_id: str) -> float:
        """Record a request; return the time the IOPub read window ends."""
        self.sent.add(msg_id)
        self.pending.add(msg_id)
        return min(time.monotonic() + self.resend_interval, self.deadline)

    def observe_iopub(self, msg: dict[str, t.Any]) -> None:
        """Mark the subscription live if ``msg`` is the status for one of our requests."""
        if (
            msg.get("msg_type", msg.get("header", {}).get("msg_type")) == "status"
            and msg.get("parent_header", {}).get("msg_id") in self.sent
        ):
            self.subscribed = True

    def observe_shell(self, msg: dict[str, t.Any]) -> None:
        self.pending.discard(msg.get("parent_header", {}).get("msg_id"))

    def remaining(self, until: float | None = None) -> float:
        return (self.deadline if until is None else until) - time.monotonic()

    def timeout_error(self, stage: str) -> TimeoutError:
        return TimeoutError(f"IOPub was not ready ({stage}) within {self.timeout:g} seconds.")


def _check_client(client: t.Any, *, want_async: bool) -> None:
    is_async = inspect.iscoroutinefunction(client.get_iopub_msg)
    if is_async and not want_async:
        raise TypeError("This client is asynchronous: use `await async_wait_for_iopub(client)`.")
    if want_async and not is_async:
        raise TypeError("This client is synchronous: use `wait_for_iopub(client)`.")


def wait_for_iopub(
    client: t.Any,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    resend_interval: float = DEFAULT_RESEND_INTERVAL,
) -> None:
    """Block until ``client`` is subscribed to the kernel's IOPub channel.

    ``client`` is a synchronous ``jupyter_client`` kernel client, such as
    ``BlockingKernelClient`` (``KernelManager.client()``), whose channels are
    started. Call this after ``start_channels()`` and before sending the first
    request whose IOPub output matters.

    The handshake sends a ``kernel_info_request`` and reads IOPub until a
    ``status`` message whose ``parent_header.msg_id`` is one of the requests sent
    arrives. If none arrives within ``resend_interval`` seconds, the request is
    sent again (the kernel may not have been listening yet), until ``timeout``.
    It then consumes the shell replies of the requests sent, so no handshake
    reply is left on the shell channel. No fixed sleep is used: each wait ends as
    soon as the message arrives.

    IOPub messages that do not match, and shell messages that are not a reply to
    a handshake request, are read and discarded. Run this before starting work on
    the client. ``status`` messages that the kernel publishes for the handshake
    after this returns (for example the ``idle`` that follows a ``busy`` one) can
    still arrive; filter IOPub messages on ``parent_header.msg_id``, as any
    consumer of execute output should.

    Parameters
    ----------
    client:
        The synchronous kernel client.
    timeout:
        Total deadline in seconds for the whole handshake.
    resend_interval:
        Seconds to wait for the ``status`` message before sending another
        ``kernel_info_request``.

    Raises
    ------
    TimeoutError
        The subscription was not confirmed before ``timeout``.
    TypeError
        ``client`` is an asynchronous client; use :func:`async_wait_for_iopub`.
    ValueError
        ``timeout`` is negative or ``resend_interval`` is not positive.
    """
    _check_client(client, want_async=False)
    hs = _Handshake(timeout, resend_interval)

    while not hs.subscribed:
        window_end = hs.sent_request(client.kernel_info())
        while not hs.subscribed:
            remaining = hs.remaining(window_end)
            if remaining <= 0:
                break
            try:
                hs.observe_iopub(client.get_iopub_msg(timeout=remaining))
            except queue.Empty:
                break
        if not hs.subscribed and hs.remaining() <= 0:
            raise hs.timeout_error("no status message")

    while hs.pending:
        remaining = hs.remaining()
        if remaining <= 0:
            raise hs.timeout_error("no kernel_info_reply")
        try:
            hs.observe_shell(client.get_shell_msg(timeout=remaining))
        except queue.Empty:
            raise hs.timeout_error("no kernel_info_reply") from None


async def async_wait_for_iopub(
    client: t.Any,
    timeout: float = DEFAULT_TIMEOUT,
    *,
    resend_interval: float = DEFAULT_RESEND_INTERVAL,
) -> None:
    """Await until ``client`` is subscribed to the kernel's IOPub channel.

    Same handshake and semantics as :func:`wait_for_iopub`, for an asynchronous
    ``jupyter_client`` client such as ``AsyncKernelClient``
    (``AsyncKernelManager.client()``). Unmatched IOPub messages are discarded.

    Raises
    ------
    TimeoutError
        The subscription was not confirmed before ``timeout``.
    TypeError
        ``client`` is a synchronous client; use :func:`wait_for_iopub`.
    ValueError
        ``timeout`` is negative or ``resend_interval`` is not positive.
    """
    _check_client(client, want_async=True)
    hs = _Handshake(timeout, resend_interval)

    while not hs.subscribed:
        window_end = hs.sent_request(client.kernel_info())
        while not hs.subscribed:
            remaining = hs.remaining(window_end)
            if remaining <= 0:
                break
            try:
                hs.observe_iopub(await client.get_iopub_msg(timeout=remaining))
            except queue.Empty:
                break
        if not hs.subscribed and hs.remaining() <= 0:
            raise hs.timeout_error("no status message")

    while hs.pending:
        remaining = hs.remaining()
        if remaining <= 0:
            raise hs.timeout_error("no kernel_info_reply")
        try:
            hs.observe_shell(await client.get_shell_msg(timeout=remaining))
        except queue.Empty:
            raise hs.timeout_error("no kernel_info_reply") from None
