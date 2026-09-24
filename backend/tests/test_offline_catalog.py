"""Offline image catalog is a fallback used only when GHCR is unreachable."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nemoclaw_reef.integrations import nemoclaw_cli  # noqa: E402


def test_no_catalog_env_means_online_behaviour(monkeypatch) -> None:
    monkeypatch.delenv("NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG", raising=False)
    assert nemoclaw_cli._offline_catalog_args() == []


def test_catalog_ignored_when_ghcr_reachable(monkeypatch, tmp_path) -> None:
    cat = tmp_path / "catalog.json"; cat.write_text("{}")
    monkeypatch.setenv("NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG", str(cat))
    monkeypatch.setattr(nemoclaw_cli, "_ghcr_reachable", lambda timeout=4.0: True)
    assert nemoclaw_cli._offline_catalog_args() == []


def test_catalog_used_when_ghcr_unreachable(monkeypatch, tmp_path) -> None:
    cat = tmp_path / "catalog.json"; cat.write_text("{}")
    monkeypatch.setenv("NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG", str(cat))
    monkeypatch.setattr(nemoclaw_cli, "_ghcr_reachable", lambda timeout=4.0: False)
    assert nemoclaw_cli._offline_catalog_args() == ["--temp-managed-runtime-catalog", str(cat)]


def test_missing_catalog_file_is_ignored(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NEMOCLAW_REEF_MANAGED_IMAGE_CATALOG", str(tmp_path / "nope.json"))
    assert nemoclaw_cli._offline_catalog_args() == []
