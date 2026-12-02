# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""Tests for cli/metrics_server.py — standalone metrics HTTP server."""
import socket
import sys
import time
import urllib.request

import pytest

from core.metrics import metrics_available
from interface.cli.metrics_server import start_metrics_server_thread


def _find_free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(not metrics_available(), reason="prometheus_client not installed")
def test_standalone_metrics_server_serves_metrics():
    """start_metrics_server_thread should respond to GET /metrics."""
    port = _find_free_port()
    start_metrics_server_thread(host="127.0.0.1", port=port)

    # Give the server thread a moment to bind
    deadline = time.time() + 3.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=1) as resp:
                if resp.status == 200:
                    body = resp.read()
                    assert b"cognirepo_" in body or b"# HELP" in body
                    return
        except Exception:
            time.sleep(0.1)
    pytest.fail("Metrics server did not respond within 3s")


@pytest.mark.skipif(not metrics_available(), reason="prometheus_client not installed")
def test_standalone_metrics_server_404_on_unknown_path():
    """Paths other than /metrics should return 404."""
    port = _find_free_port()
    start_metrics_server_thread(host="127.0.0.1", port=port)

    deadline = time.time() + 3.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/notfound", timeout=1
            ):
                pass
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
            return
        except Exception:
            time.sleep(0.1)
    pytest.fail("Server did not respond within 3s")


def test_cli_metrics_exits_with_hint_when_prometheus_missing(monkeypatch, capsys):
    """`cognirepo metrics` must fail fast instead of serving 501 on every scrape."""
    import core.metrics as metrics_mod
    import interface.cli.main as cli

    monkeypatch.setattr(metrics_mod, "metrics_available", lambda: False)
    monkeypatch.setattr(sys, "argv", ["cognirepo", "metrics", "--port", "19090"])
    started = []
    monkeypatch.setattr(
        "interface.cli.metrics_server.run_metrics_server",
        lambda **kwargs: started.append(kwargs),
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1, "a missing dependency must be a non-zero exit"
    assert not started, "the port must not be bound without prometheus_client"
    err = capsys.readouterr().err
    assert "cognirepo[metrics]" in err


def test_cli_metrics_starts_server_when_prometheus_available(monkeypatch):
    """With prometheus_client present the command starts the server as before."""
    import core.metrics as metrics_mod
    import interface.cli.main as cli

    monkeypatch.setattr(metrics_mod, "metrics_available", lambda: True)
    monkeypatch.setattr(sys, "argv", ["cognirepo", "metrics", "--port", "19091"])
    calls = {}
    monkeypatch.setattr(
        "interface.cli.metrics_server.run_metrics_server",
        lambda **kwargs: calls.update(kwargs),
    )

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 0
    assert calls == {"host": "127.0.0.1", "port": 19091}
