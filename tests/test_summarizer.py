# pylint: disable=redefined-outer-name
# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

import os
import pytest
import json
from unittest.mock import MagicMock, patch
from intelligence.indexer.summarizer import SummarizationEngine

def test_summarize_file_logic(isolated_cognirepo):  # pylint: disable=unused-argument
    engine = SummarizationEngine()
    
    # Mock ASTIndexer to return some dummy data
    with patch("intelligence.indexer.ast_indexer.ASTIndexer") as mock_indexer_cls:
        mock_indexer = mock_indexer_cls.return_value
        mock_indexer.index_data = {
            "files": {
                "test.py": {
                    "symbols": [
                        {"name": "AuthManager", "type": "CLASS", "docstring": "Manages authentication tokens."},
                        {"name": "verify_token", "type": "FUNCTION", "docstring": "Verify an auth token."}
                    ],
                    "language": "python"
                }
            }
        }
        mock_indexer.load = MagicMock()

        summary = engine.summarize_file("test.py")
        assert summary["path"] == "test.py"
        assert "AuthManager" in summary["classes"]
        assert "verify_token" in summary["functions"]
        assert "auth" in summary["purpose"].lower()

def test_run_full_summarization(isolated_cognirepo, tmp_path):  # pylint: disable=unused-argument
    engine = SummarizationEngine(project_root=str(tmp_path))
    
    # Mock ASTIndexer
    with patch("intelligence.indexer.ast_indexer.ASTIndexer") as mock_indexer_cls:
        mock_indexer = mock_indexer_cls.return_value
        mock_indexer.index_data = {
            "files": {
                "src/main.py": {
                    "symbols": [{"name": "main", "type": "FUNCTION", "docstring": "Main entry point."}],
                    "language": "python"
                },
                "src/utils.py": {
                    "symbols": [{"name": "helper", "type": "FUNCTION", "docstring": "Helper function."}],
                    "language": "python"
                }
            }
        }
        mock_indexer.load = MagicMock()
        mock_indexer.save = MagicMock()
        mock_indexer.faiss_meta = []
        mock_indexer._ensure_faiss = MagicMock()
        
        # Mock embeddings to avoid real model load
        with patch("data.memory.embeddings.get_model") as mock_get_model:
            mock_model = mock_get_model.return_value
            mock_model.encode.return_value = MagicMock(astype=lambda x: MagicMock())
            
            # We need to make sure directories are created
            os.makedirs(tmp_path / ".cognirepo" / "index", exist_ok=True)
            
            result = engine.run_full_summarization()
            
            assert "repo" in result
            assert "directories" in result
            assert "files" in result
            assert "src/main.py" in result["files"]
            
            save_path = tmp_path / ".cognirepo" / "index" / "summaries.json"
            assert os.path.exists(save_path)
            with open(save_path, "r") as f:
                saved_data = json.load(f)
                assert "repo" in saved_data

def test_summarize_embed_only_respects_scope(isolated_cognirepo, tmp_path, monkeypatch, capsys):
    import sys
    from interface.cli import main as cli_main

    scoped_dir = tmp_path / "pkg" / "sub"
    other_dir = tmp_path / "pkg" / "other"
    scoped_dir.mkdir(parents=True)
    other_dir.mkdir(parents=True)

    cognirepo_index = tmp_path / ".cognirepo" / "index"
    cognirepo_index.mkdir(parents=True, exist_ok=True)
    summaries_payload = {
        "repo": "test",
        "directories": {},
        "files": {},
        "_structured": {
            "files": {
                "pkg/sub/a.py": {"path": "pkg/sub/a.py", "purpose": "Sub A", "classes": [], "functions": ["fn_a"]},
                "pkg/other/b.py": {"path": "pkg/other/b.py", "purpose": "Other B", "classes": [], "functions": ["fn_b"]},
            },
            "directories": {},
        },
    }
    (cognirepo_index / "summaries.json").write_text(json.dumps(summaries_payload), encoding="utf-8")

    embedded_batches: list[dict] = []

    def fake_embed_summaries(self, indexer, file_summaries):
        embedded_batches.append(dict(file_summaries))

    mock_indexer = MagicMock()
    mock_indexer.load = MagicMock()
    mock_indexer.save = MagicMock()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(SummarizationEngine, "_embed_summaries", fake_embed_summaries)
    monkeypatch.setattr("intelligence.indexer.ast_indexer.ASTIndexer", lambda graph=None: mock_indexer)
    monkeypatch.setattr("data.graph.knowledge_graph.KnowledgeGraph", lambda: MagicMock())
    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--embed-only", "--scope", "pkg/sub"])

    cli_main.main()

    assert len(embedded_batches) == 1
    assert list(embedded_batches[0].keys()) == ["pkg/sub/a.py"]
    assert "pkg/other/b.py" not in embedded_batches[0]
    out = capsys.readouterr().out
    assert "1 files" in out


def test_summarize_nonexistent_scope_exits_nonzero(isolated_cognirepo, tmp_path, monkeypatch, capsys):
    import sys
    from interface.cli import main as cli_main

    monkeypatch.chdir(tmp_path)

    for extra_args in ([], ["--embed-only"]):
        monkeypatch.setattr(
            sys,
            "argv",
            ["cognirepo", "summarize", "--scope", "does/not/exist", *extra_args],
        )
        with pytest.raises(SystemExit) as exc_info:
            cli_main.main()
        assert exc_info.value.code != 0
        err = capsys.readouterr().err.lower()
        assert "does not exist" in err or "scope" in err
