# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#500 — with no cached embedding model and no network, commands that need embeddings printed
fastembed's long traceback. ``get_model()`` now raises ``EmbeddingModelUnavailable`` naming the
model, the underlying error and the fix, and the CLI prints that one line and exits 1. A model that
is cached but fails to load is not reported as a missing download. Commands that do not embed
(``lookup-symbol``) are unaffected.
"""
from __future__ import annotations

import io
import sys
from contextlib import redirect_stderr, redirect_stdout

import pytest

_FASTEMBED_ERROR = ValueError(
    "Could not load model sentence-transformers/all-MiniLM-L6-v2 from any source."
)


@pytest.fixture
def model_unavailable(monkeypatch, tmp_path):
    """Make the fastembed loader fail as it does offline with an empty cache."""
    from data.memory import embeddings

    def _boom(*_a, **_kw):
        raise _FASTEMBED_ERROR

    monkeypatch.setattr(embeddings, "MODEL", None)
    monkeypatch.setattr("fastembed.TextEmbedding", _boom)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "empty-cache"))
    return str(tmp_path / "empty-cache")


def _run_main(*args) -> tuple[int, str, str]:
    """Run the real entry point (``main``, which owns the error handling) in-process."""
    from interface.cli import main as cli_mod
    out, err = io.StringIO(), io.StringIO()
    old_argv = sys.argv
    sys.argv = ["cognirepo", *args]
    code = 0
    try:
        with redirect_stdout(out), redirect_stderr(err):
            cli_mod.main()
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        sys.argv = old_argv
    return code, out.getvalue(), err.getvalue()


def test_get_model_names_model_and_fix(model_unavailable):
    from data.memory.embeddings import EMBED_MODEL_NAME, EmbeddingModelUnavailable, get_model
    with pytest.raises(EmbeddingModelUnavailable) as info:
        get_model()
    msg = str(info.value)
    assert EMBED_MODEL_NAME in msg
    assert model_unavailable in msg
    assert "FASTEMBED_CACHE_PATH" in msg
    assert "network" in msg
    assert "not in the cache" in msg
    # the real cause stays visible on the same line (review on #509)
    assert "ValueError: Could not load model sentence-transformers/all-MiniLM-L6-v2 from any source." in msg
    assert "\n" not in msg
    assert info.value.__cause__ is _FASTEMBED_ERROR


def _cache_with_model(root):
    """A cache dir holding a (fake) model file in fastembed's Hugging Face layout."""
    model = root / "models--Qdrant--all-MiniLM-L6-v2-onnx" / "snapshots" / "abc123" / "model.onnx"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"not really onnx")
    return model


@pytest.mark.parametrize("error", [
    OSError(13, "Permission denied"),
    RuntimeError("[ONNXRuntimeError] : 7 : INVALID_PROTOBUF : Load model failed\nsecond line"),
])
def test_cached_model_that_fails_to_load_is_not_called_missing(monkeypatch, tmp_path, error):
    """A cached but damaged or unreadable model must not be reported as a missing download."""
    from data.memory import embeddings
    from data.memory.embeddings import EmbeddingModelUnavailable, get_model

    def _boom(*_a, **_kw):
        raise error

    cache = tmp_path / "cache"
    _cache_with_model(cache)
    monkeypatch.setattr(embeddings, "MODEL", None)
    monkeypatch.setattr("fastembed.TextEmbedding", _boom)
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(cache))
    with pytest.raises(EmbeddingModelUnavailable) as info:
        get_model()
    msg = str(info.value)
    assert "not in the cache" not in msg
    assert "could not be downloaded" not in msg
    assert str(cache) in msg
    assert type(error).__name__ + ":" in msg
    assert str(error).splitlines()[0] in msg
    assert "second line" not in msg
    assert "\n" not in msg
    assert info.value.__cause__ is error


def test_uncached_os_error_keeps_its_cause(model_unavailable, monkeypatch):
    """An OSError with an empty cache (e.g. unwritable cache dir) still shows the OSError."""
    from data.memory.embeddings import EmbeddingModelUnavailable, get_model

    def _boom(*_a, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("fastembed.TextEmbedding", _boom)
    with pytest.raises(EmbeddingModelUnavailable) as info:
        get_model()
    assert "OSError: [Errno 28] No space left on device" in str(info.value)


def test_cache_dir_defaults_to_fastembed_tmp(monkeypatch):
    import os
    import tempfile
    from data.memory.embeddings import embedding_cache_dir
    monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
    assert embedding_cache_dir() == os.path.join(tempfile.gettempdir(), "fastembed_cache")


@pytest.mark.parametrize("args", [
    ("store-memory", "hello"),
    ("retrieve-memory", "hello"),
])
def test_cli_prints_one_line_and_exits_1(isolated_cognirepo, model_unavailable, args):
    code, _out, err = _run_main(*args)
    assert code == 1
    assert "Traceback" not in err
    assert "cognirepo: could not load the embedding model sentence-transformers/all-MiniLM-L6-v2" in err
    assert "FASTEMBED_CACHE_PATH" in err
    assert "ValueError: Could not load model" in err
    assert len(err.strip().splitlines()) == 1


def test_lookup_symbol_does_not_need_the_model(isolated_cognirepo, model_unavailable):
    from data.memory import embeddings
    from interface.server.mcp_server import lookup_symbol
    assert isinstance(lookup_symbol("anything"), list)
    assert embeddings.MODEL is None
