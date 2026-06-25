"""
CLI entry point: boomi-mule-converter

Usage:
    boomi-mule-converter migrate --source export.zip --name order-api
    python -m boomi_mule_converter.cli.main migrate ...
    python boomi_mule_cli.py migrate ...
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from boomi_mule_converter.branding import CLI_DESCRIPTION, CLI_PROG
from boomi_mule_converter.migration_pipeline import BoomiMuleConverter


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(name)-30s | %(levelname)-5s | %(message)s",
        datefmt="%H:%M:%S",
    )


def _check_env_keys() -> None:
    if not os.getenv("GOOGLE_API_KEY"):
        print("\n⚠️  WARNING: GOOGLE_API_KEY is not set.")
        print("   Generator/Fixer LLM will be skipped (deterministic-only mode).")
        print("   Set GOOGLE_API_KEY in .env at the project root.")
        print("   Example: GOOGLE_API_KEY=AIza...\n")


def cli(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog=CLI_PROG, description=CLI_DESCRIPTION)
    sub = p.add_subparsers(dest="command", required=True)

    m = sub.add_parser("migrate", help="Run full migration pipeline")
    m.add_argument("--source", "-s", required=True)
    m.add_argument("--name", "-n", default="migrated-boomi-app")
    m.add_argument("--output", "-o", default=None)
    m.add_argument("--verbose", "-v", action="store_true")

    v = sub.add_parser("validate", help="Parse and emit IR only")
    v.add_argument("--source", "-s", required=True)

    sub.add_parser("jobs", help="List completed jobs")

    args = p.parse_args(argv)
    _setup_logging()
    _check_env_keys()
    if getattr(args, "verbose", False):
        logging.getLogger().setLevel(logging.DEBUG)

    converter = BoomiMuleConverter()

    if args.command == "migrate":

        def cb(phase, pct, msg):
            print(f"  [{pct:3d}%] {phase:<12} {msg}")

        print(f"\n⚡ Dell Boomi → Mule 4  |  source={args.source}  project={args.name}\n")
        result = converter.migrate(args.source, args.name, args.output, cb)
        print()
        if result["status"] == "SUCCESS":
            s = result.get("statistics", {})
            ll = result.get("llmStats", {})
            print(f"✅ Success! → {result['projectRoot']}")
            print(
                f"   Files={result['totalFiles']}  Flows={s.get('flows_generated', '?')}  "
                f"Det%={s.get('deterministic_ratio', '?')}  "
                f"LLM_calls={ll.get('call_count', 0)}  tokens={ll.get('total_tokens', 0)}"
            )
        else:
            print(f"❌ Failed: {result.get('error')}")
            sys.exit(1)

    elif args.command == "validate":
        print(json.dumps(converter.validate_ir(args.source), indent=2))

    elif args.command == "jobs":
        print(json.dumps(converter.list_jobs(), indent=2))


if __name__ == "__main__":
    cli()
