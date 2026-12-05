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
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


@pytest.fixture(autouse=True)
def _isolate_default_portfolio_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolated_dir = str(tmp_path / "_isolated_default_portfolio")
    # Patch both module aliases (`portfolio_manager` and `scripts.portfolio_manager`)
    # without touching DEFAULT_DB_PATH so test fixtures overriding DEFAULT_PORTFOLIO_DIR still take effect.
    import portfolio_manager as pm_top

    from scripts import portfolio_manager as pm_pkg

    monkeypatch.setattr(pm_top, "DEFAULT_PORTFOLIO_DIR", isolated_dir)
    monkeypatch.setattr(pm_pkg, "DEFAULT_PORTFOLIO_DIR", isolated_dir)
