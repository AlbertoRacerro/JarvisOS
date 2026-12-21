"""Offline unit tests for Spec 497: POSIX-safe DEFAULT_DATA_ROOT in app.core.config."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from app.core import config

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_posix_default_data_root_is_absolute_and_outside_repo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("JARVISOS_DATA_ROOT", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    config.get_settings.cache_clear()
    try:
        settings = config.get_settings()
        assert settings.data_root.is_absolute()
        assert "C:" not in str(settings.data_root)
        assert ":" not in str(settings.data_root)
        assert settings.data_root == tmp_path / "home" / ".local" / "share" / "jarvisos"
        resolved = settings.data_root.resolve()
        assert REPO_ROOT.resolve() not in resolved.parents and resolved != REPO_ROOT.resolve()
    finally:
        config.get_settings.cache_clear()


def test_posix_default_data_root_respects_xdg_data_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    xdg_dir = tmp_path / "xdg-data"
    monkeypatch.delenv("JARVISOS_DATA_ROOT", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_dir))
    monkeypatch.setattr(os, "name", "posix")
    config.get_settings.cache_clear()
    try:
        settings = config.get_settings()
        assert settings.data_root == xdg_dir / "jarvisos"
        assert settings.data_root.is_absolute()
    finally:
        config.get_settings.cache_clear()


def test_jarvisos_data_root_override_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    override = tmp_path / "explicit-root"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-ignored"))
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(override))
    monkeypatch.setattr(os, "name", "posix")
    config.get_settings.cache_clear()
    try:
        assert config.get_settings().data_root == override
    finally:
        config.get_settings.cache_clear()


def test_windows_nt_keeps_c_jarvisos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVISOS_DATA_ROOT", raising=False)
    monkeypatch.setattr(
        config,
        "os",
        SimpleNamespace(name="nt", environ=os.environ, getenv=os.getenv),
    )
    monkeypatch.setattr(config, "Path", PureWindowsPath)
    config.get_settings.cache_clear()
    try:
        assert config.default_data_root() == PureWindowsPath(r"C:\JarvisOS")
        assert config.get_settings().data_root == PureWindowsPath(r"C:\JarvisOS")
    finally:
        config.get_settings.cache_clear()
