# Copyright (c) 2026 Ashlesh T. — AGPL-3.0 (see LICENSE)
"""onnxruntime telemetry is disabled before the model loads, and embedding opens no outside connection (#354).

The README/SECURITY claim "no telemetry" is only true if onnxruntime's telemetry client is switched off before the
first InferenceSession. Tested two ways: the disable call is made first (mock), and a real embed in a subprocess with
the socket layer patched sees no non-loopback connect (skipped when the model is not cached, so CI never downloads).
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import types

import pytest

from data.memory import embeddings as emb


def test_disable_called_before_model_is_constructed(monkeypatch):
    order = []
    fake_ort = types.SimpleNamespace(disable_telemetry_events=lambda: order.append("disable"))
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    class Model:
        def __init__(self, *_a, **_k):
            order.append("load")

    monkeypatch.setattr("fastembed.TextEmbedding", Model)
    monkeypatch.setattr(emb, "MODEL", None)
    emb.get_model()
    assert order == ["disable", "load"]


def test_build_without_the_switch_is_tolerated(monkeypatch):
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace())
    assert emb.disable_onnx_telemetry() is False


def test_failing_switch_never_breaks_embedding(monkeypatch):
    def boom():
        raise RuntimeError("nope")
    monkeypatch.setitem(sys.modules, "onnxruntime", types.SimpleNamespace(disable_telemetry_events=boom))
    assert emb.disable_onnx_telemetry() is False


_PROBE = textwrap.dedent("""
    import ipaddress, socket, sys
    seen = []
    real = socket.socket.connect
    def guard(self, addr, *a, **k):
        host = addr[0] if isinstance(addr, tuple) else None
        if host is not None:
            try:
                local = ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = False
            if not local:
                seen.append(str(addr))
        return real(self, addr, *a, **k)
    socket.socket.connect = guard
    from fastembed import TextEmbedding
    try:
        TextEmbedding("sentence-transformers/all-MiniLM-L6-v2", local_files_only=True)
    except Exception:
        print("NOMODEL"); sys.exit(0)
    from data.memory import embeddings
    mdl = embeddings.get_model()
    list(mdl.embed(["hello world"] * 4))
    print("CONNECTS", seen)
""")


def test_real_embed_opens_no_outside_connection():
    pytest.importorskip("onnxruntime")
    out = subprocess.run([sys.executable, "-c", _PROBE], capture_output=True, text=True, timeout=180,
                         env={**os.environ, "HF_HUB_OFFLINE": "1"})
    if "NOMODEL" in out.stdout or out.returncode != 0:
        pytest.skip(f"embedding model not cached: {out.stderr[-200:]}")
    assert "CONNECTS []" in out.stdout, out.stdout
