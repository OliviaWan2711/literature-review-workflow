#!/usr/bin/env python3
"""Read, checkpoint and synthesize local research papers without external APIs."""
import argparse
import json
from pathlib import Path
import sys

from common import Problem, lock, read
from project import settings
from reading import (ABSTRACT, DEFAULT_LIBRARY, DEPTHS, FAILED, FULL, KINDS, METADATA, MISSING, MODES, NOTE_FORMATS,
                     SECTION, Reading, descriptors)
from records import classify
from workflow_state import require_stage
from zotero import Zotero

BASES = {"full": FULL, "sections": SECTION, "abstract": ABSTRACT, "metadata": METADATA,
         "missing": MISSING, "extraction": FAILED}
TOPIC_HELP = "Supply a topic ID. Repeat for multiple topics."


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, default=Path(".literature"))
    p.add_argument("--library", type=Path, help="Shared local library for general reading notes")
    p.add_argument("--config", type=Path)
    s = p.add_subparsers(dest="cmd", required=True)
    add = s.add_parser("add")
    target = add.add_mutually_exclusive_group(required=True)
    target.add_argument("--metadata", type=Path)
    target.add_argument("--candidate")
    target.add_argument("--item", help="Personal library Zotero item key")
    target.add_argument("--collection", help="Personal library Zotero collection key or exact name")
    add.add_argument("--verified-metadata", type=Path, help="Apply source-verified bibliographic corrections to one work")
    add.add_argument("--pdf", type=Path, help="Read a local PDF already lawfully held")
    add.add_argument("--attachment", help="Use a specific Zotero PDF attachment")
    add.add_argument("--mode", choices=(*MODES, "both"), default="general")
    add.add_argument("--depth", choices=(*DEPTHS, "auto"))
    add.add_argument("--scope", choices=("complete", "excerpt", "unknown"), default="unknown")
    add.add_argument("--context", type=Path)
    add.add_argument("--topic", action="append", default=[], help=TOPIC_HELP)
    add.add_argument("--max-items", type=positive, help="Limit the number of collection entries queued")
    add.add_argument("--basis", choices=("abstract", "metadata", "missing", "extraction"))
    status = s.add_parser("status")
    status.add_argument("job", nargs="?")
    status.add_argument("--next", type=positive, help="Return the highest priority unfinished jobs")
    for command in ("pages", "render", "checkpoint", "adopt", "evidence-check", "finish", "sync"):
        q = s.add_parser(command)
        q.add_argument("job")
        if command == "pages":
            q.add_argument("range")
            q.add_argument("--layout", action="store_true")
        elif command == "render":
            q.add_argument("page", type=positive)
            q.add_argument("output", type=Path)
        elif command == "adopt":
            q.add_argument("from_job")
        elif command in ("checkpoint", "evidence-check"):
            q.add_argument("file", type=Path)
        elif command == "finish":
            q.add_argument("markdown", type=Path)
            q.add_argument("--evidence", type=Path)
            q.add_argument("--basis", choices=tuple(BASES), required=True)
            q.add_argument("--format", choices=NOTE_FORMATS)
            q.add_argument("--revise", action="store_true")
    evidence = s.add_parser("evidence")
    evidence.add_argument("terms", nargs="*")
    evidence.add_argument("--kind", choices=KINDS)
    evidence.add_argument("--topic", action="append", default=[], help=TOPIC_HELP)
    evidence.add_argument("--limit", type=positive, default=30)
    for command in ("synthesis-input", "synthesis-save"):
        q = s.add_parser(command)
        q.add_argument("kind", choices=KINDS)
        q.add_argument("--topic", action="append", default=[], help=TOPIC_HELP)
        if command == "synthesis-save":
            q.add_argument("markdown", type=Path)
    return p


def positive(text):
    n = int(text)
    if n <= 0:
        raise argparse.ArgumentTypeError("Expected a positive number")
    return n


def priority(row):
    screen = row.get("screen", {})
    return {"Core": 200, "Relevant": 100}.get(screen.get("tier"), 0) + int(screen.get("priority", 0))


def enqueue(a, r):
    discovery = read(r.project / "state.json", {}).get("rows", {})
    screening = {row["zotero_key"]: row for row in discovery.values() if row.get("zotero_key")}
    if a.attachment and (a.collection or a.pdf or a.metadata):
        raise Problem("--attachment needs a bibliographic Zotero item or mapped candidate")
    if a.collection and (a.pdf or a.verified_metadata or a.max_items is None):
        raise Problem("Collection reading needs an explicit --max-items and uses local Zotero attachments")
    if a.depth == "auto" and not a.collection:
        raise Problem("Auto depth plans apply to collections")
    modes = MODES if a.mode == "both" else (a.mode,)
    jobs = []
    if a.collection:
        z = Zotero()
        collections = z.collections()
        direct = [x for x in collections if x["key"] == a.collection]
        targets = direct or [x for x in collections if x["name"] == a.collection]
        if len(targets) != 1:
            raise Problem("Select one Zotero collection by key")
        members = sorted(z.top(targets[0]["key"]),
                         key=lambda item: (-priority(screening.get(item["key"], {})), item["title"].casefold(), item["key"]))
        for n, item in enumerate(members[:a.max_items]):
            depth = a.depth or "auto"
            if depth == "auto":
                deep, focused = r.cfg["batch_deep"], r.cfg["batch_focused"]
                depth = "deep" if n < deep else ("focused" if n < deep + focused else "screening")
            row = screening.get(item["key"], {})
            pdf, provenance, options = (None, {"key": item["key"], "server": z.server}, []) if a.basis else descriptors(z, item)
            jobs.extend(r.register(item, modes, depth, pdf=pdf, zotero=provenance, options=options,
                                   scope=a.scope, context=a.context, topics=a.topic or row.get("topics", []),
                                   priority=priority(row), basis=BASES.get(a.basis)))
        return {"queued_from": targets[0]["name"], "collection_size": len(members), "jobs": jobs}
    pdf = a.pdf
    z_ref, options = None, []
    row = discovery.get(a.candidate, {})
    if a.metadata:
        record = read(a.metadata)
    elif a.item or row.get("zotero_key"):
        if row and (pdf or a.basis) and not a.item:
            # Local files work independently of desktop availability.
            record = row["record"]
        else:
            z = Zotero()
            record = z.item(a.item or row["zotero_key"])
            binding = read(r.project / "state.json", {}).get("zotero_server")
            if row and (binding and binding != z.server or classify(row["record"], record) != "same"):
                raise Problem("Recheck candidate identity against the current Zotero library")
            if not pdf and not a.basis:
                pdf, z_ref, options = descriptors(z, record, a.attachment)
            else:
                z_ref = {"key": record["key"], "server": z.server}
    elif row:
        record = row["record"]
        staged = r.project / "staged" / (a.candidate + ".pdf")
        if not pdf and not a.basis and staged.is_file():
            pdf = staged
    else:
        raise Problem("Unknown literature candidate")
    if a.attachment and not z_ref:
        raise Problem("Candidate has no mapped Zotero attachment")
    if a.verified_metadata:
        correction = read(a.verified_metadata)
        updated = {**record, **correction}
        if classify(record, updated) != "same":
            raise Problem("Verified metadata must describe the same edition")
        record = updated
    return r.register(record, modes, a.depth or r.cfg["default_depth"], pdf=pdf, zotero=z_ref, options=options,
                      scope=a.scope, context=a.context, topics=a.topic or row.get("topics", []),
                      priority=priority(row), basis=BASES.get(a.basis))


def dispatch(a, r):
    if a.cmd == "add":
        return enqueue(a, r)
    if a.cmd == "status":
        if a.job:
            job = r.job(a.job)
            return {**r.brief(job), "checkpoints": list(job["checkpoints"].values()),
                    "bibliography": job["record"], "zotero": job["zotero"], "source_pdf": job["pdf"]}
        if a.next:
            jobs = [j for j in r.current_jobs() if j["state"] in ("queued", "reading")]
            return [r.brief(j) for j in sorted(jobs, key=lambda j: (-j["priority"], j["created_at"]))[:a.next]]
        return [r.brief(j) for j in r.state["jobs"].values()]
    if a.cmd == "evidence":
        return r.search(a.terms, a.topic, a.kind)[:a.limit]
    if a.cmd == "synthesis-input":
        return r.search([], a.topic, "method" if a.kind == "method" else None, atlas=True)
    if a.cmd == "synthesis-save":
        return r.synthesis(a.kind, a.topic, a.markdown.read_text(encoding="utf-8"))
    job = r.job(a.job)
    if a.cmd == "pages":
        return r.pages(job, a.range, a.layout)
    if a.cmd == "render":
        if a.output.suffix.lower() != ".png" or a.output.exists():
            raise Problem("Render output requires an unused .png file path")
        return r.render(job, a.page, a.output)
    if a.cmd == "checkpoint":
        return r.checkpoint(job, read(a.file))
    if a.cmd == "adopt":
        return r.adopt(job, r.job(a.from_job))
    if a.cmd == "evidence-check":
        evidence, refs = r.evidence(job, read(a.file))
        return {"evidence": evidence, "refs": refs}
    if a.cmd == "finish":
        return r.finalize(job, a.markdown.read_text(encoding="utf-8"), read(a.evidence, []) if a.evidence else [],
                          BASES[a.basis], revise=a.revise,
                          output_format=a.format or r.preferred_format(job, BASES[a.basis]))
    if a.cmd == "sync":
        return r.sync(job)
    raise Problem("Unknown reading command")


def main():
    p = cli()
    a = p.parse_args()
    project = a.project.expanduser().resolve()
    try:
        cfg = settings(a.config or project / "config.json")
        default_path = cfg["reading"].get("general_library") or DEFAULT_LIBRARY
        library = Path(a.library or default_path).expanduser().resolve()
        guided_commands = {
            "add": ("reading",), "checkpoint": ("reading",), "adopt": ("reading",),
            "finish": ("reading",), "sync": ("reading", "review-outline", "review", "complete"),
            "pages": ("reading", "review-outline", "review"),
            "render": ("reading", "review-outline", "review"),
            "synthesis-save": ("review-outline", "review"),
        }
        with lock(project / "project.lock"), lock(project / "reading" / ".session.lock"):
            if a.cmd in guided_commands:
                require_stage(project, guided_commands[a.cmd])
            reader = Reading(project, library, cfg)
            if a.cmd in ("pages", "render") and reader.guided():
                stage = read(project / "workflow.json")["stage"]
                if stage != "reading" and reader.job(a.job)["state"] != "complete":
                    raise Problem("Reopen reading to work on an unfinished source")
            result = dispatch(a, reader)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (Problem, OSError, KeyError, TypeError, ValueError) as exc:
        print(str(exc) if isinstance(exc, Problem) else f"Reading command failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
