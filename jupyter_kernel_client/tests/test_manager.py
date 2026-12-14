
# Copyright (c) 2023-2024 Datalayer, Inc.
# Copyright (c) 2025      Google
#
# BSD 3-Clause License

from unittest import mock

import pytest
import requests
from requests.exceptions import HTTPError

from jupyter_kernel_client.manager import KernelHttpManager, fetch
from jupyter_kernel_client import JupyterKernelClient


def test_fetch_preserves_provider_authorization_and_queries_jupyter_token(monkeypatch):
    captured = {}

    class Response:
        def raise_for_status(self):
            return None

    def get(url, **kwargs):
        captured.update(url=url, **kwargs)
        return Response()

    monkeypatch.setattr("jupyter_kernel_client.manager.requests.get", get)

    fetch(
        "https://provider.example/api/kernels",
        token="jupyter-token",
        headers={"Authorization": "Bearer provider-token"},
    )

    assert captured["headers"]["Authorization"] == "Bearer provider-token"
    assert captured["params"]["token"] == "jupyter-token"


@pytest.mark.parametrize("server_url", ["http://localhost:8888", "http://localhost:8888/"])
def test_start_kernel_and_list_kernels_use_the_same_url(server_url):
    manager = KernelHttpManager(server_url=server_url, token="t")

    with mock.patch("jupyter_kernel_client.manager.fetch") as mock_fetch:
        mock_fetch.return_value.json.return_value = {"id": "abc", "execution_state": "starting"}
        manager.start_kernel("python3")
        start_url = mock_fetch.call_args.args[0]

    with mock.patch("jupyter_kernel_client.manager.fetch") as mock_fetch:
        mock_fetch.return_value.json.return_value = []
        manager.list_kernels()
        list_url = mock_fetch.call_args.args[0]

    assert start_url == "http://localhost:8888/api/kernels"
    assert list_url == "http://localhost:8888/api/kernels"


@pytest.mark.parametrize("status", [404, 410])
def test_shutdown_kernel_forgets_a_kernel_the_server_no_longer_has(status):
    manager = KernelHttpManager(server_url="http://localhost:8888", token="t")
    with mock.patch("jupyter_kernel_client.manager.fetch") as mock_fetch:
        mock_fetch.return_value.json.return_value = {"id": "abc", "execution_state": "idle"}
        manager.start_kernel("python3")

    response = requests.Response()
    response.status_code = status
    with mock.patch(
        "jupyter_kernel_client.manager.fetch", side_effect=HTTPError(response=response)
    ):
        manager.shutdown_kernel(now=True)

    # Gone from the server, so a new one can be started.
    assert not manager.has_kernel


def test_list_kernels(jupyter_server):
    port, token = jupyter_server

    # Start a kernel to ensure the list is not empty
    with JupyterKernelClient(server_url=f"http://localhost:{port}", token=token) as kernel:
        kernel_id = kernel.id
        # The manager is created after the kernel is started to ensure we can list it.
        manager = KernelHttpManager(server_url=f"http://localhost:{port}", token=token)
        kernels = manager.list_kernels()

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


def _capture_fetch(monkeypatch):
    captured = {}

    class Response:
        def raise_for_status(self):
            return None

    def get(url, **kwargs):
        captured.update(url=url, **kwargs)
        return Response()

    monkeypatch.setattr("jupyter_kernel_client.manager.requests.get", get)
    return captured


def test_fetch_preserves_lowercase_authorization_header(monkeypatch):
    captured = _capture_fetch(monkeypatch)

    fetch(
        "https://provider.example/api/kernels",
        token="jupyter-token",
        headers={"authorization": "Bearer provider-token"},
    )

    assert captured["headers"]["authorization"] == "Bearer provider-token"
    assert "Authorization" not in captured["headers"]
    assert captured["params"]["token"] == "jupyter-token"


def test_fetch_accepts_params_none_with_provider_authorization(monkeypatch):
    captured = _capture_fetch(monkeypatch)

    fetch(
        "https://provider.example/api/kernels",
        token="jupyter-token",
        headers={"Authorization": "Bearer provider-token"},
        params=None,
    )

    assert captured["headers"]["Authorization"] == "Bearer provider-token"
    assert captured["params"] == {"token": "jupyter-token"}
