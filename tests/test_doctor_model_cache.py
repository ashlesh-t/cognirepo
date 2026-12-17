# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#501 — ``cognirepo doctor`` reports whether the embedding model itself is cached, with the cache
path. A missing model is a warning (not an error), and the check never downloads it.
"""
from __future__ import annotations

import json
import os

import pytest

from data.memory.embeddings import EMBED_MODEL_NAME, find_cached_model


class _NoLoadTextEmbedding:
    """fastembed stand-in: lists the model but fails the test if anything tries to load it."""

    def __init__(self, *_a, **_kw):
        raise AssertionError("doctor must not load (and so download) the embedding model")

    @staticmethod
    def list_supported_models():
        return [{
            "model": EMBED_MODEL_NAME,
            "sources": {"hf": "Qdrant/all-MiniLM-L6-v2-onnx"},
            "model_file": "model.onnx",
        }]


def _touch(path) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"onnx")
    return str(path)


@pytest.fixture
def no_load(monkeypatch):
    monkeypatch.setattr("fastembed.TextEmbedding", _NoLoadTextEmbedding)


def test_finds_model_in_hugging_face_layout(tmp_path, no_load):
    path = _touch(tmp_path / "models--Qdrant--all-MiniLM-L6-v2-onnx" / "snapshots" / "abc123" / "model.onnx")
    assert find_cached_model(str(tmp_path)) == path


def test_finds_model_in_legacy_tarball_layout(tmp_path, no_load):
    path = _touch(tmp_path / "fast-all-MiniLM-L6-v2" / "model.onnx")
    assert find_cached_model(str(tmp_path)) == path


def test_empty_or_missing_cache_is_none_and_not_created(tmp_path, no_load):
    assert find_cached_model(str(tmp_path)) is None
    missing = tmp_path / "does-not-exist"
    assert find_cached_model(str(missing)) is None
    assert not missing.exists()


def _doctor_model_check(capsys) -> tuple[dict, dict]:
    from interface.cli.main import _cmd_doctor
    _cmd_doctor(as_json=True)
    report = json.loads(capsys.readouterr().out)
    checks = [c for c in report["checks"] if c["message"].startswith("Embedding model")]
    assert len(checks) == 1
    return report, checks[0]


def test_doctor_warns_with_cache_path_when_model_missing(isolated_cognirepo, tmp_path, monkeypatch, no_load, capsys):
    cache = tmp_path / "empty-cache"
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(cache))
    report, check = _doctor_model_check(capsys)
    assert check["status"] == "warn"
    assert str(cache) in check["message"]
    assert "FASTEMBED_CACHE_PATH" in check["hint"]
    assert report["warnings"] >= 1
    assert not cache.exists()  # nothing was downloaded or created


def test_doctor_ok_with_cache_path_when_model_cached(isolated_cognirepo, tmp_path, monkeypatch, no_load, capsys):
    cache = tmp_path / "cache"
    _touch(cache / "models--Qdrant--all-MiniLM-L6-v2-onnx" / "snapshots" / "rev" / "model.onnx")
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(cache))
    _report, check = _doctor_model_check(capsys)
    assert check["status"] == "ok"
    assert str(cache) in check["message"]
