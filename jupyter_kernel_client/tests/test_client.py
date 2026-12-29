# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

import asyncio
import os
from platform import node
import time
from unittest.mock import Mock

import pytest
import numpy as np
import pandas as pd

from jupyter_kernel_client import JupyterKernelClient, KernelState, VariableDescription
from jupyter_kernel_client.wsclient import KernelWebSocketClient


def _execute_with_retry(kernel: JupyterKernelClient, code: str, timeout: float = 60.0, attempts: int = 2):
    """Execute code with a lightweight retry for transient CI kernel delays."""
    last_exc: Exception | None = None
    for idx in range(attempts):
        try:
            return kernel.execute(code, timeout=timeout)
        except TimeoutError as exc:
            last_exc = exc
            if idx < attempts - 1:
                time.sleep(0.2)
                continue
            raise
    raise RuntimeError("unreachable") from last_exc


def test_execution_as_context_manager(jupyter_server):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        reply = kernel.execute(
            """import os
from platform import node
print(f"Hey {os.environ.get('USER', 'John Smith')} from {node()}.")
"""
        )

        assert reply["execution_count"] == 1
        assert reply["outputs"] == [
            {
                "output_type": "stream",
                "name": "stdout",
                "text": f"Hey {os.environ.get('USER', 'John Smith')} from {node()}.\n",
            }
        ]
        assert reply["status"] == "ok"


def test_execution_no_context_manager(jupyter_server):
    port, token = jupyter_server

    kernel = JupyterKernelClient(server_url=f"http://localhost:{port}", token=token)
    kernel.start()
    try:
        reply = kernel.execute(
            """import os
from platform import node
print(f"Hey {os.environ.get('USER', 'John Smith')} from {node()}.")
"""
        )
    finally:
        kernel.stop()

    assert reply["execution_count"] == 1
    assert reply["outputs"] == [
        {
            "output_type": "stream",
            "name": "stdout",
            "text": f"Hey {os.environ.get('USER', 'John Smith')} from {node()}.\n",
        }
    ]
    assert reply["status"] == "ok"


def test_kernel_state_and_ready_wait(jupyter_server):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        kernel.wait_for_ready()
        assert kernel.state is KernelState.IDLE
        assert kernel.wait_for_state("idle") is KernelState.IDLE

        kernel.execute("pass")
        assert kernel.state is KernelState.IDLE


def test_list_kernels_client(jupyter_server):
    port, token = jupyter_server

    # Start a kernel to ensure the list is not empty
    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        kernel_id = kernel.id

        # Use a new client to list the kernels
        listing_client = JupyterKernelClient(server_url=f"http://localhost:{port}", token=token)
        kernels = listing_client.list_kernels()

        assert isinstance(kernels, list)
        assert len(kernels) > 0

        # Check that the kernel we started is in the list
        found = False
        for k in kernels:
            assert "id" in k
            assert "name" in k
            if k["id"] == kernel_id:
                found = True

        assert found, f"Kernel with id {kernel_id} not found in the list of running kernels."


def test_list_variables(jupyter_server):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        kernel.execute(
            """a = 1.0
b = "hello the world"
c = {3, 4, 5}
d = {"name": "titi"}
"""
        )

        variables = kernel.list_variables()

    expected_by_name = {
        "a": VariableDescription(
            name="a",
            type=["builtins", "float"],
            size=None,
        ),
        "b": VariableDescription(
            name="b",
            type=["builtins", "str"],
            size=None,
        ),
        "c": VariableDescription(
            name="c",
            type=["builtins", "set"],
            size=None,
        ),
        "d": VariableDescription(
            name="d",
            type=["builtins", "dict"],
            size=None,
        ),
    }

    variables_by_name = {variable["name"]: variable for variable in variables}
    for name, expected in expected_by_name.items():
        assert name in variables_by_name
        assert variables_by_name[name] == expected


@pytest.mark.parametrize(
    "variable,set_variable,expected",
    (
        ("a", "a = 1.0", ({"text/plain": "1.0"}, {})),
        ("b", 'b = "hello the world"', ({"text/plain": "'hello the world'"}, {})),
        ("c", "c = {3, 4, 5}", ({"text/plain": "{3, 4, 5}"}, {})),
        ("d", "d = {'name': 'titi'}", ({"text/plain": "{'name': 'titi'}"}, {})),
    ),
)
def test_get_all_mimetype_variables(jupyter_server, variable, set_variable, expected):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        _execute_with_retry(kernel, f"{set_variable}\nprint('__set__')", timeout=60)

        values = kernel.get_variable_mimetypes(variable)

    assert values == expected


@pytest.mark.parametrize(
    "variable,set_variable,expected",
    (
        ("a", "a = 1.0", ({"text/plain": "1.0"}, {})),
        ("b", 'b = "hello the world"', ({"text/plain": "'hello the world'"}, {})),
        ("c", "c = {3, 4, 5}", ({"text/plain": "{3, 4, 5}"}, {})),
        ("d", "d = {'name': 'titi'}", ({"text/plain": "{'name': 'titi'}"}, {})),
    ),
)
def test_get_textplain_variables(jupyter_server, variable, set_variable, expected):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        _execute_with_retry(kernel, f"{set_variable}\nprint('__set__')", timeout=60)

        values = kernel.get_variable_mimetypes(variable, "text/plain")

    assert values == expected


@pytest.mark.parametrize(
    "variable,value",
    (
        ("lst", [1, 2, 3, 4]),
        # Keep payloads representative but smaller to avoid CI kernel round-trip
        # timeouts under constrained runners.
        ("arr", np.random.randn(20000)),
        ("df", pd.DataFrame({'values': np.random.randn(1000), 'categories': np.random.choice(['A', 'B', 'C'], 1000), 'integers': np.random.randint(1, 100, 1000)})),
        ("s", pd.Series(np.random.randn(20000))),
    ),
)
def test_set_variable_and_get_variable(jupyter_server, variable, value):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        kernel.set_variable(variable, value)
        retrieved_value = kernel.get_variable(variable)

    if isinstance(value, pd.DataFrame):
        pd.testing.assert_frame_equal(value, retrieved_value)  # type: ignore
    elif isinstance(value, pd.Series):
        pd.testing.assert_series_equal(value, retrieved_value)  # type: ignore
    elif isinstance(value, np.ndarray):
        assert (value == retrieved_value).all()
    else:
        assert value == retrieved_value


@pytest.mark.parametrize(
    "variable,value",
    (
        ("lst", [1, 2, 3, 4]),
        ("arr", np.random.randn(10)),
    ),
)
def test_set_variables_on_execute(jupyter_server, variable, value):
    port, token = jupyter_server
    variables = {variable: value}
    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        reply = kernel.execute(f'print({variable})', variables=variables, timeout=60)
        assert reply["execution_count"] == 1
        assert reply["outputs"] == [
            {
                "output_type": "stream",
                "name": "stdout",
                "text": f"{value}\n",
            }
        ]
        assert reply["status"] == "ok"


@pytest.mark.parametrize(
    "variable,set_variable,expected",
    (
        ("a", "a = 1.0", ({"text/plain": "1.0"}, {})),
        ("b", 'b = "hello the world"', ({"text/plain": "'hello the world'"}, {})),
        ("c", "c = {3, 4, 5}", ({"text/plain": "{3, 4, 5}"}, {})),
        ("d", "d = {'name': 'titi'}", ({"text/plain": "{'name': 'titi'}"}, {})),
    ),
)
def test_set_variables(jupyter_server, variable, set_variable, expected):
    port, token = jupyter_server

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        _execute_with_retry(kernel, f"{set_variable}\nprint('__set__')", timeout=60)

        values = kernel.get_variable_mimetypes(variable)

    assert values == expected


@pytest.mark.asyncio
async def test_multi_execution_in_event_loop(jupyter_server):
    port, token = jupyter_server

    current_user = os.environ.get('USER', 'John Smith')
    current_node = node()

    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        all = await asyncio.gather(
            asyncio.to_thread(
                kernel.execute,
                f"""import os
from platform import node
import time
time.sleep(5)
print(f"Hey {{os.environ.get('USER', 'John Smith')}} from {{node()}}.")
"""
            ),
            asyncio.to_thread(
                kernel.execute,
                """import time
time.sleep(1)
print("Hello")"""
            ),
        )

        assert all[0]["execution_count"] == 1
        assert all[0]["outputs"] == [
            {
                "output_type": "stream",
                "name": "stdout",
                "text": f"Hey {current_user} from {current_node}.\n",
            }
        ]
        assert all[0]["status"] == "ok"

        assert all[1]["execution_count"] == 2
        assert all[1]["outputs"] == [
            {
                "output_type": "stream",
                "name": "stdout",
                "text": "Hello\n",
            }
        ]
        assert all[1]["status"] == "ok"


@pytest.mark.parametrize(
    "shutdown_now, expected",
    [
        # The shutdown request is sent on the websocket, so before it is closed.
        (False, [("shutdown_kernel", False), "stop_channels"]),
        # The HTTP DELETE does not need the websocket.
        (True, ["stop_channels", ("shutdown_kernel", True)]),
    ],
)
def test_stop_closes_the_websocket_after_a_deferred_shutdown(shutdown_now, expected):
    kernel = JupyterKernelClient(server_url="http://localhost:8888", token="token")
    calls = []
    manager = Mock()
    manager.has_kernel = True
    manager.client.stop_channels.side_effect = lambda: calls.append("stop_channels")
    manager.shutdown_kernel.side_effect = lambda now, timeout: calls.append(("shutdown_kernel", now))
    kernel._manager = manager

    kernel.stop(shutdown_kernel=True, shutdown_now=shutdown_now)

    assert calls == expected


def test_stop_closes_channels_if_deferred_shutdown_fails():
    kernel = JupyterKernelClient(server_url="http://localhost:8888", token="token")
    manager = Mock()
    manager.has_kernel = True
    manager.shutdown_kernel.side_effect = TimeoutError("refresh failed")
    kernel._manager = manager

    with pytest.raises(TimeoutError, match="refresh failed"):
        kernel.stop(shutdown_now=False)

    manager.has_kernel = False
    manager.client.stop_channels.assert_called_once_with()


def test_stop_releases_replacement_kernel(monkeypatch):
    fetch = Mock(return_value=Mock(status_code=204, reason="No Content"))
    fetch.return_value.json.side_effect = [
        {"id": "shared", "execution_state": "idle"},
        {"id": "fresh", "execution_state": "starting"},
    ]
    monkeypatch.setattr("jupyter_kernel_client.manager.fetch", fetch)
    monkeypatch.setattr(KernelWebSocketClient, "start_channels", Mock())
    monkeypatch.setattr(KernelWebSocketClient, "stop_channels", Mock())

    kernel = JupyterKernelClient(
        server_url="http://localhost:8888", token="token", kernel_id="shared"
    )
    kernel.start()
    kernel.stop()
    assert kernel.id == "shared"

    kernel.start()
    kernel.stop(shutdown_kernel=True)
    kernel.start()
    kernel.stop(shutdown_kernel=False)
    assert kernel.id == "fresh"

    kernel.start()
    kernel.stop()
    deleted = [
        call.args[0].split("/")[-1]
        for call in fetch.call_args_list
        if call.kwargs["method"] == "DELETE"
    ]
    assert deleted == ["shared", "fresh"]


def test_is_alive_passes_its_timeout_to_the_manager():
    kernel = JupyterKernelClient(server_url="http://localhost:8888", token="token")
    manager = Mock()
    manager.is_alive.return_value = True
    kernel._manager = manager

    assert kernel.is_alive(timeout=2.5) is True

    manager.is_alive.assert_called_once_with(timeout=2.5)
