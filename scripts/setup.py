#!/usr/bin/env python3
"""Check local prerequisites or enter an OpenAlex key through a private prompt."""
import argparse
import getpass
import json
import platform
import re
import subprocess
import sys

if sys.version_info < (3, 9):
    sys.exit("Python 3.9 or later is required.")

from common import HOME, Problem, atomic, credential
from pdfs import poppler


def status():
    tools = {}
    for name in ("pdfinfo", "pdftotext", "pdftoppm"):
        try:
            tools[name] = poppler(name)
        except Problem:
            tools[name] = None
    return {"python": platform.python_version(), "poppler": tools,
            "openalex_key_configured": bool(credential("OPENALEX_API_KEY"))}


def enter_key(terminal=False):
    if terminal:
        if not sys.stdin.isatty():
            raise Problem("The hidden terminal prompt needs an interactive terminal")
        return getpass.getpass("OpenAlex API key: ")
    if platform.system() != "Darwin":
        raise Problem("Use an interactive terminal with --terminal or configure OPENALEX_API_KEY")
    statement = """
    function run() {
        const app = Application.currentApplication();
        app.includeStandardAdditions = true;
        return app.displayDialog("Paste your OpenAlex API key", {
            defaultAnswer: "", hiddenAnswer: true, buttons: ["Cancel", "Save"],
            defaultButton: "Save", cancelButton: "Cancel", withTitle: "Literature Review Workflow"
        }).textReturned;
    }
    """
    result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", statement],
                            capture_output=True, text=True, timeout=180)
    if result.returncode:
        raise Problem("The private dialog was cancelled or could not open")
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    configure = sub.add_parser("openalex")
    configure.add_argument("--terminal", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "check":
            output = status()
        else:
            secret = enter_key(args.terminal).strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{10,256}", secret):
                raise Problem("The entry is empty or does not look like an OpenAlex API key")
            with atomic(HOME / "openalex.key") as stream:
                stream.write(secret + "\n")
            output = {"openalex_key_saved": True, "next": "Run lit.py budget to verify activation and free quota"}
        print(json.dumps(output, indent=2))
    except (Problem, OSError, subprocess.TimeoutExpired):
        error = sys.exc_info()[1]
        print(str(error) if isinstance(error, Problem) else "Local setup operation could not complete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
