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
    assert "Embedded 1 file summaries" in out

    (tmp_path / "pkg" / "empty").mkdir()
    monkeypatch.setattr(
        sys,
        "argv",
        ["cognirepo", "summarize", "--embed-only", "--scope", "pkg/empty"],
    )
    with pytest.raises(SystemExit) as exc_info:
        cli_main.main()
    assert exc_info.value.code == 1
    assert "no summaries found" in capsys.readouterr().err.lower()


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
        assert exc_info.value.code == 1
        err = capsys.readouterr().err.lower()
        assert "does not exist" in err or "scope" in err


def test_summarize_dot_and_dot_slash_scopes(isolated_cognirepo, tmp_path, monkeypatch):  # pylint: disable=unused-argument
    import sys
    from core.config.paths import get_path
    from interface.cli import main as cli_main

    (tmp_path / ".cognirepo").mkdir(exist_ok=True)
    (tmp_path / ".cognirepo" / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "other").mkdir(parents=True)

    mock_indexer = MagicMock()
    mock_indexer.index_data = {
        "files": {
            "pkg/sub/a.py": {
                "symbols": [{"name": "fn_a", "type": "FUNCTION", "docstring": "Sub A."}],
                "language": "python",
            },
            "pkg/other/b.py": {
                "symbols": [{"name": "fn_b", "type": "FUNCTION", "docstring": "Other B."}],
                "language": "python",
            },
        }
    }
    mock_indexer.load = MagicMock()
    mock_indexer.save = MagicMock()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("intelligence.indexer.ast_indexer.ASTIndexer", lambda graph=None: mock_indexer)
    monkeypatch.setattr("data.graph.knowledge_graph.KnowledgeGraph", lambda: MagicMock())

    # Both normalized spellings must select only pkg/sub/a.py.
    monkeypatch.setattr(SummarizationEngine, "_embed_summaries", lambda self, idx, sums: None)
    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", "pkg/sub"])
    cli_main.main()
    sums_file = get_path("index/summaries.json")
    saved = json.loads(open(sums_file, encoding="utf-8").read())
    assert list(saved["files"].keys()) == ["pkg/sub/a.py"]

    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", "./pkg/sub"])
    cli_main.main()

    saved = json.loads(open(sums_file, encoding="utf-8").read())
    assert list(saved["files"].keys()) == ["pkg/sub/a.py"]

    # A Windows-style separator spelling resolves to the same subdirectory.
    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", r"pkg\sub"])
    cli_main.main()
    saved_backslash = json.loads(open(sums_file, encoding="utf-8").read())
    assert list(saved_backslash["files"].keys()) == ["pkg/sub/a.py"]

    # --scope . matches all files in the repository.
    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", "."])
    cli_main.main()
    saved_all = json.loads(open(sums_file, encoding="utf-8").read())
    assert sorted(saved_all["files"].keys()) == ["pkg/other/b.py", "pkg/sub/a.py"]

    # --embed-only with --scope ./pkg/sub and --scope .
    embedded_batches: list[list[str]] = []
    monkeypatch.setattr(
        SummarizationEngine,
        "_embed_summaries",
        lambda self, idx, sums: embedded_batches.append(sorted(sums.keys())),
    )

    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--embed-only", "--scope", "./pkg/sub"])
    cli_main.main()
    assert embedded_batches[-1] == ["pkg/sub/a.py"]

    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--embed-only", "--scope", "."])
    cli_main.main()
    assert embedded_batches[-1] == ["pkg/other/b.py", "pkg/sub/a.py"]


def test_normalize_scope_rejects_non_directory(isolated_cognirepo, tmp_path):
    from intelligence.indexer.summarizer import _normalize_scope_prefix

    file_path = tmp_path / "scope.txt"
    file_path.write_text("not a directory", encoding="utf-8")

    with pytest.raises(ValueError, match="not an existing directory"):
        _normalize_scope_prefix("scope.txt", str(tmp_path))


def test_summarize_absolute_and_outside_root_scopes(isolated_cognirepo, tmp_path, monkeypatch, capsys):  # pylint: disable=unused-argument
    import sys
    from interface.cli import main as cli_main

    repo = tmp_path / "repo"
    sub = repo / "pkg" / "sub"
    outside = tmp_path / "outside"
    sub.mkdir(parents=True)
    outside.mkdir(parents=True)
    (repo / ".cognirepo").mkdir()
    (repo / ".cognirepo" / "config.json").write_text("{}", encoding="utf-8")

    mock_indexer = MagicMock()
    mock_indexer.index_data = {
        "files": {
            "pkg/sub/a.py": {
                "symbols": [{"name": "fn_a", "type": "FUNCTION", "docstring": "Sub A."}],
                "language": "python",
            },
        }
    }
    mock_indexer.load = MagicMock()

    monkeypatch.chdir(repo)
    monkeypatch.setattr("intelligence.indexer.ast_indexer.ASTIndexer", lambda graph=None: mock_indexer)
    monkeypatch.setattr("data.graph.knowledge_graph.KnowledgeGraph", lambda: MagicMock())
    monkeypatch.setattr(SummarizationEngine, "_embed_summaries", lambda self, idx, sums: None)

    # Valid absolute path inside repo root succeeds
    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", str(sub)])
    cli_main.main()
    out = capsys.readouterr().out
    assert "Files summarized       : 1" in out

    # Path outside repo root (../outside) exits 1
    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", "../outside"])
    with pytest.raises(SystemExit) as exc_info:
        cli_main.main()
    assert exc_info.value.code == 1
    assert "outside" in capsys.readouterr().err.lower()


def test_summarize_empty_existing_scope_exits_one(isolated_cognirepo, tmp_path, monkeypatch, capsys):  # pylint: disable=unused-argument
    import sys
    from interface.cli import main as cli_main

    (tmp_path / ".cognirepo").mkdir(exist_ok=True)
    (tmp_path / ".cognirepo" / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "assets").mkdir()

    mock_indexer = MagicMock()
    mock_indexer.index_data = {
        "files": {
            "pkg/a.py": {
                "symbols": [{"name": "fn_a", "type": "FUNCTION", "docstring": "A."}],
                "language": "python",
            },
        }
    }
    mock_indexer.load = MagicMock()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("intelligence.indexer.ast_indexer.ASTIndexer", lambda graph=None: mock_indexer)
    monkeypatch.setattr("data.graph.knowledge_graph.KnowledgeGraph", lambda: MagicMock())
    monkeypatch.setattr(SummarizationEngine, "_embed_summaries", lambda self, idx, sums: None)

    monkeypatch.setattr(sys, "argv", ["cognirepo", "summarize", "--scope", "assets"])
    with pytest.raises(SystemExit) as exc_info:
        cli_main.main()
    assert exc_info.value.code == 1
    assert "matched scope" in capsys.readouterr().err.lower()
