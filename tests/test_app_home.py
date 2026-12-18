import os
from pathlib import Path

import pytest
import run


def test_app_home_uses_local_app_data_by_default_on_windows(monkeypatch, tmp_path):
    if os.name != "nt":
        pytest.skip("Windows-specific default path")
    monkeypatch.delenv("TGCLEANER_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    assert run.app_home() == (tmp_path / "LocalAppData" / "TelegramCleaner").resolve()


def test_app_home_respects_explicit_override(monkeypatch, tmp_path):
    custom = tmp_path / "custom-data"
    monkeypatch.setenv("TGCLEANER_HOME", str(custom))
    assert run.app_home() == custom.resolve()


def test_default_app_home_is_outside_source_tree_when_not_windows(monkeypatch):
    if os.name == "nt":
        pytest.skip("Non-Windows fallback")
    monkeypatch.delenv("TGCLEANER_HOME", raising=False)
    project_root = Path(__file__).resolve().parents[1]
    home = run.app_home()
    assert home != project_root and project_root not in home.parents
