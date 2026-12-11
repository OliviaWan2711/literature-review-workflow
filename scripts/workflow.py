#!/usr/bin/env python3
"""Manage approval snapshots for a guided literature review."""
import argparse
import json
from pathlib import Path
import sys

from common import Problem, lock
from project import settings
from workflow_state import STAGES, Workflow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path(".literature"))
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="Snapshot a new or revised plan for user approval")
    plan.add_argument("map", type=Path)
    plan.add_argument("--context", type=Path, required=True)
    plan.add_argument("--report", type=Path, required=True)
    plan.add_argument("--mode", choices=("quick", "deep", "exhaustive"))
    plan.add_argument("--max-new", type=int)
    submit = commands.add_parser("submit", help="Snapshot a stage report for user approval")
    submit.add_argument("stage", choices=STAGES[1:])
    submit.add_argument("report", type=Path)
    submit.add_argument("--artifact", type=Path, help="Saved review outline or draft for approval")
    approve = commands.add_parser("approve", help="Record actual user approval of the current snapshot")
    approve.add_argument("token")
    reopen = commands.add_parser("reopen", help="Reopen a stage at the user's explicit request")
    reopen.add_argument("stage", choices=STAGES[1:])
    reopen.add_argument("--reason", required=True)
    commands.add_parser("status")
    args = parser.parse_args()
    root = args.project.expanduser().resolve()
    try:
        with lock(root / "project.lock"):
            workflow = Workflow(root, settings(args.config or root / "config.json"))
            if args.command == "plan":
                result = workflow.propose(args.map, args.context, args.report, args.mode, args.max_new)
            elif args.command == "submit":
                result = workflow.submit(args.stage, args.report, args.artifact)
            elif args.command == "approve":
                result = workflow.approve(args.token)
            elif args.command == "reopen":
                result = workflow.reopen(args.stage, args.reason)
            else:
                result = workflow.summary()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (Problem, OSError, KeyError, TypeError, ValueError) as error:
        print(str(error) if isinstance(error, Problem) else f"Workflow command failed ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
