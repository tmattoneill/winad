"""Shared fixtures."""

from __future__ import annotations

import socket
from typing import Any

import pytest

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any lookup or connection to a non-loopback host. Enrichment tests make no network
    calls; local sockets (fake CDP servers) stay allowed."""
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        host = address[0] if isinstance(address, tuple) else address
        if host not in _LOOPBACK:
            raise AssertionError(f"test tried to reach the network: {address!r}")
        real_connect(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in _LOOPBACK:
            raise AssertionError(f"test tried to resolve {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(autouse=True)
def _isolated_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never read the real data folder or the repo's .env.local: a rules overlay, secrets or
    enrichment config there would change results. Tests that need a particular home set
    WINAD_HOME themselves (monkeypatch overrides this)."""
    import winad.secrets

    monkeypatch.setenv("WINAD_HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.setattr(winad.secrets, "dev_env_path", lambda: None)
