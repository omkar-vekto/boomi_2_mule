#!/usr/bin/env python3
"""Repo-root CLI entry (same as: python -m boomi_mule_converter.cli.main)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from boomi_mule_converter.cli.main import cli  # noqa: E402

if __name__ == "__main__":
    cli()
