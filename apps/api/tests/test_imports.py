"""Each process starts from a different module, and a circular import only shows from some."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "atlas.main",
        "atlas.reindex",
        "atlas.ingestion.pipeline",
        "atlas.worker",
        "atlas.maintenance",
        "atlas.rag.research",
        "atlas.rag.tools",
        "atlas.rag.retrieve",
        "atlas.rag.service",
        "atlas.rag.surroundings",
        "atlas.evaluation.answer_run",
    ],
)
def test_each_entry_point_imports_on_its_own(module: str) -> None:
    done = subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr[-2000:]
