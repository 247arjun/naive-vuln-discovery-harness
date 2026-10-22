from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from naivediscoveryharness.runner import (
    CONTEXT_TIERS,
    REASONING_EFFORTS,
    HarnessError,
    RunConfig,
    run_discovery,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="naivediscoveryharness",
        description="Ask Copilot CLI to find security vulnerabilities in code and/or Azure inventory.",
    )
    parser.add_argument(
        "--code",
        "--repository",
        dest="repository",
        type=Path,
        help="local source repository",
    )
    parser.add_argument(
        "--config",
        "--inventory",
        dest="inventory",
        type=Path,
        help="Azure inventory file or directory",
    )
    parser.add_argument("--model", default="auto", help="Copilot model name (default: auto)")
    parser.add_argument(
        "--reasoning-effort",
        choices=REASONING_EFFORTS,
        help="reasoning effort supported by the selected model (default: Copilot default)",
    )
    parser.add_argument(
        "--context",
        dest="context_tier",
        choices=CONTEXT_TIERS,
        help="context window tier supported by the selected model (default: Copilot default)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(".naivediscoveryharness-runs"),
        help="directory for run artifacts",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=1800,
        metavar="SECONDS",
        help="maximum run duration (default: 1800)",
    )
    parser.add_argument(
        "--copilot-command",
        default="copilot",
        metavar="COMMAND",
        help="Copilot CLI executable (default: copilot)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = run_discovery(
            RunConfig(
                repository=args.repository,
                inventory=args.inventory,
                output_dir=args.output_dir,
                model=args.model,
                timeout_seconds=args.timeout,
                copilot_command=args.copilot_command,
                reasoning_effort=args.reasoning_effort,
                context_tier=args.context_tier,
            )
        )
    except (HarnessError, FileNotFoundError, PermissionError) as error:
        parser.error(str(error))

    if result.report:
        print(result.report.rstrip())
    print(f"\nArtifacts: {result.run_dir}", file=sys.stderr)
    if result.timed_out:
        print("Copilot CLI timed out.", file=sys.stderr)
    elif result.returncode != 0:
        print(f"Copilot CLI exited with status {result.returncode}.", file=sys.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())