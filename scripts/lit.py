#!/usr/bin/env python3
"""Command-line mechanics for the Social Science Literature Search Agent Skill."""
import argparse
import json
from pathlib import Path
import sys

from acquire import archive, inventory, manual, ris, stage
from common import Problem, lock, read
from project import Project, settings, validate_map
from sources import Sources
from workflow_state import plan_scope, require_stage
from zotero import LIB, Zotero


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, default=Path(".literature"))
    p.add_argument("--config", type=Path)
    sub = p.add_subparsers(dest="cmd", required=True)
    init = sub.add_parser("init")
    init.add_argument("map", type=Path)
    init.add_argument("--context", type=Path)
    init.add_argument("--mode", choices=["quick", "deep", "exhaustive"])
    init.add_argument("--max-new", type=int)
    for cmd in ("budget", "zotero-check", "zotero-authorize", "status", "report", "export-ris"):
        sub.add_parser(cmd)
    update = sub.add_parser("update-map")
    update.add_argument("file", type=Path)
    enqueue = sub.add_parser("enqueue")
    enqueue.add_argument("file", type=Path)
    run = sub.add_parser("run")
    run.add_argument("--steps", type=positive, default=10)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("file", type=Path)
    ls = sub.add_parser("candidates")
    ls.add_argument("--topic")
    ls.add_argument("--status", default="Unscreened")
    ls.add_argument("--limit", type=positive, default=25)
    record = sub.add_parser("record")
    record.add_argument("id")
    screen = sub.add_parser("screen")
    screen.add_argument("file", type=Path)
    yields = sub.add_parser("round")
    yields.add_argument("topic")
    yields.add_argument("source")
    yields.add_argument("query_ids", nargs="+")
    yields.add_argument("--independent", action="store_true")
    batch = sub.add_parser("next-batch")
    batch.add_argument("--max-new", type=int)
    stop = sub.add_parser("stop")
    stop.add_argument("reason")
    acq = sub.add_parser("archive")
    acq.add_argument("--steps", type=positive, default=80)
    only = acq.add_mutually_exclusive_group()
    only.add_argument("--only-pdf", action="store_true")
    only.add_argument("--metadata-only", action="store_true")
    preview = sub.add_parser("stage")
    preview.add_argument("--steps", type=positive, default=5)
    inbox = sub.add_parser("manual")
    inbox.add_argument("--apply", action="store_true")
    inbox.add_argument("--filename", help="Inbox PDF basename after the title and edition have been checked")
    inbox.add_argument("--item", help="Explicit existing Zotero item key in this project")
    inbox.add_argument("--excerpt-title", help="Store these chapters or pages without marking the whole work available")
    inbox.add_argument("--confirm", help="File-and-item confirmation code shown by the explicit assignment preview")
    scan = sub.add_parser("inventory")
    scan.add_argument("--limit", type=positive, default=20)
    return p


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("Must be a positive number")
    return number


def dispatch(a, project, sources):
    cmd = a.cmd
    if cmd in ("init", "run", "archive", "stage", "screen", "round", "enqueue", "ingest",
               "update-map", "next-batch", "stop", "export-ris") or (cmd == "manual" and a.apply):
        require_stage(project.root, ("acquisition",) if cmd != "init" else ())
    if cmd == "zotero-check":
        z = Zotero()
        return {"local_reads": isinstance(z.read(LIB + "/collections", {"limit": 1}), list),
                "documented_local_writes": bool(z.server), "schema": z.schema, "stored_authorization": bool(z.token)}
    if cmd == "zotero-authorize":
        return Zotero().authorize()
    if cmd == "budget":
        status = sources.oa.status()
        if project.state:
            project.state["budget"] = status
            project.save()
        return status
    if cmd == "init":
        project.init(a.map, a.context, a.mode or project.cfg["mode"], a.max_new)
        return project.export()
    project.require()
    if cmd == "status":
        return project.summary()
    if cmd == "report":
        return project.export()
    if cmd == "inventory":
        status, rows = inventory(project, Zotero())
        fields = ("key", "title", "DOI", "ISBN", "date", "creators", "itemType", "tags", "collections")
        return {**status, "sample": [{k: r[k] for k in fields if k in r} for r in rows[:a.limit]]}
    if cmd == "update-map":
        new = read(a.file)
        validate_map(new)
        previous = {t["id"]: (t["name"], t.get("parent")) for t in project.plan["topics"]}
        updated = {t["id"]: (t["name"], t.get("parent")) for t in new["topics"]}
        if new["project"] != project.plan["project"] or any(updated.get(k) != v for k, v in previous.items()):
            raise Problem("Use stable collection and topic identities when updating the map")
        if project.state.get("workflow_revision") and plan_scope(new) != plan_scope(project.plan):
            raise Problem("Use workflow.py plan to confirm a change to guided research scope")
        from common import write
        write(project.map_path, new)
        return {"topics": len(updated)}
    if cmd == "enqueue":
        project.enqueue(read(a.file))
        project.save()
        return project.summary()["query_queue"]
    if cmd == "run":
        skipped = project.run(sources, a.steps)
        summary = project.export()
        return {"temporarily_skipped": skipped, **summary}
    if cmd == "ingest":
        batch = read(a.file)
        meta = batch["query"]
        if meta.get("source") != "web" or meta.get("op") != "verified" or not meta.get("text"):
            raise Problem("Ingest requires a distinct verified web query or citation trail")
        key = project.add_query(meta, completed=True)
        project.state["queries"][key]["attempts"] = 1
        project.store_results(key, {"records": batch["records"]})
        return {"query": key, "count": len(batch["records"])}
    if cmd == "candidates":
        return project.shortlist(a.topic, a.status, a.limit)
    if cmd == "record":
        row = project.state["rows"].get(a.id)
        if not row:
            raise Problem("Unknown candidate ID")
        return row
    if cmd == "screen":
        project.screen(read(a.file))
        return project.export()
    if cmd == "round":
        return project.round(a.topic, a.source, a.query_ids, a.independent)
    if cmd == "next-batch":
        if project.state["intents"]:
            raise Problem("Reconcile interrupted Zotero writes before starting a new batch")
        cap = a.max_new if a.max_new is not None else project.cfg["modes"][project.state["mode"]]["max_new"]
        if cap < 0:
            raise Problem("max_new must be nonnegative")
        project.state.update(batch=project.state["batch"] + 1, max_new=cap, stop_reason=None)
        project.event("next_batch", max_new=cap)
        return {"batch": project.state["batch"], "max_new": cap}
    if cmd == "stop":
        project.state["stop_reason"] = a.reason
        project.event("stop", reason=a.reason)
        return project.export()
    if cmd == "archive":
        n = archive(project, sources, only_pdf=a.only_pdf, limit=a.steps, take_pdf=not a.metadata_only)
        return {"processed": n, **project.export()}
    if cmd == "stage":
        n = stage(project, sources, a.steps)
        return {"checked": n, **project.export()}
    if cmd == "manual":
        result = manual(project, write_pdf=a.apply, filename=a.filename, item=a.item, excerpt_title=a.excerpt_title,
                        confirm=a.confirm)
        project.export()
        return result
    if cmd == "export-ris":
        return {"pending_import": ris(project)}
    raise Problem("Unknown command")


def main():
    parser = cli()
    args = parser.parse_args()
    root = args.project.expanduser().resolve()
    try:
        config = settings(args.config or root / "config.json")
        if args.cmd in ("zotero-check", "zotero-authorize") or (args.cmd == "budget" and not root.is_dir()):
            output = dispatch(args, Project(root, config), Sources(config, root / "cache"))
        else:
            if not root.is_dir() and args.cmd != "init":
                raise Problem("Project directory does not exist")
            with lock(root / "project.lock"):
                project = Project(root, config)
                output = dispatch(args, project, Sources(config, root / "cache"))
        print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
    except (Problem, OSError, KeyError, TypeError, ValueError) as exc:
        # No upstream bodies, headers, or query-string credentials in errors.
        print(str(exc) if isinstance(exc, Problem) else f"Local command failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
