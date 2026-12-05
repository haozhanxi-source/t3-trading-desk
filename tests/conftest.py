"""Shared pytest isolation safeguards.

Prevent unit tests that forget to override `portfolio_manager.DEFAULT_PORTFOLIO_DIR`
from writing mock opportunities or positions into the live `portfolio/` ledger.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


@pytest.fixture(autouse=True)
def _isolate_default_portfolio_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import portfolio_manager

    isolated_dir = tmp_path / "_isolated_default_portfolio"
    monkeypatch.setattr(portfolio_manager, "DEFAULT_PORTFOLIO_DIR", str(isolated_dir))
    monkeypatch.setattr(portfolio_manager, "DEFAULT_DB_PATH", isolated_dir / "portfolio.db")
