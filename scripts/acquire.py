"""Archive screened works, acquire OA PDFs and process a manual-download inbox."""
from copy import deepcopy
from pathlib import Path
import re
from urllib.parse import urlsplit

from common import Problem, atomic, digest, external_pdf, lock, now, public_link, write
from pdfs import CHAPTER_COVER, PREVIEW, book_compatible, conflicts_with_work, identify, inspect, match, md5_file, parse
from records import Index, extra_ids, primary_doi
from sources import ACCOUNT_LOCK, OA_ID
from zotero import ROLES, VENUE_FIELDS, Zotero, key_ok

RANK = {"published": 0, "accepted": 1, "preprint": 2, "unknown": 3}


def acquire(project, sources, key, row, max_size):
    record = row["record"]
    filename = project.root / "staged" / (key + ".pdf")
    if filename.is_file():
        if match(inspect(filename, max_size), record):
            return filename
        raise Problem("Staged PDF needs identity or completeness review")

    tried = set()
    issues = []

    def download(locs):
        for location in sorted(locs, key=lambda loc: RANK.get(loc.get("version"), 3)):
            url = public_link(location.get("pdf"))
            if not (url and location.get("oa") and url not in tried):
                continue
            if len(tried) >= project.cfg["pdf_max_requests_per_work"]:
                return
            tried.add(url)
            try:
                body = external_pdf(url, max_size, project.cfg.get("pdf_dns_relay_hosts", []))
                return accept(body, location.get("source", "OA"), location.get("version", "unknown"))
            except Problem as exc:
                issues.append(f"{urlsplit(url).hostname}: {exc}")

    def accept(body, provider, version):
        if not body.startswith(b"%PDF-"):
            raise Problem("Endpoint did not return PDF bytes")
        try:
            with atomic(filename, binary=True) as f:
                f.write(body)
                f.flush()
                if not match(inspect(Path(f.name), max_size), record):
                    raise Problem("PDF needs identity or completeness review")
        except ValueError:
            raise Problem("PDF parser could not establish document completeness") from None
        row.update(pdf_source=provider, pdf_version=version, pdf_status="Staged", pdf_failure=None)
        project.save()
        return filename

    if found := download(record.get("oa_locations", [])):
        return found
    try:
        supplemental = sources.unpaywall(primary_doi(record))
    except Problem as exc:
        supplemental = []
        issues.append(f"Unpaywall: {exc}")
    if found := download(supplemental):
        return found
    # Source-specific OA alternatives verified by the agent are included in
    # oa_locations. Budgeted cache is only attempted after reviewing those avenues.
    oa_id = extra_ids(record).get("OpenAlex", "")
    if (record.get("cached_pdf") and row["screen"].get("external_oa_reviewed") and
            project.cfg["openalex"]["cached_pdf"] and OA_ID.fullmatch(oa_id)):
        try:
            data = sources.oa.call(f"/works/{oa_id}.pdf", content=True, limit=max_size)
            project.state["budget"] = sources.oa.info
            project.event("cached_pdf", id=key, budget=sources.oa.info)
            return accept(data, "OpenAlex cache", "unknown")
        except Problem as exc:
            issues.append(f"OpenAlex cache: {exc}")
    raise Problem("；".join(issues) or "暂无已核实开放 PDF。请检查出版社或机构授权入口。")


def project_binding(project, z, *, set_binding=False):
    existing = project.state.get("zotero_server")
    if existing and existing != z.server:
        raise Problem("Zotero library profile changed. Review the project mappings before writing")
    if set_binding and not existing:
        if not z.server:
            raise Problem("Zotero 10+ local write capability is required")
        project.state["zotero_server"] = z.server
        project.save()


def inventory(project, z):
    project_binding(project, z)
    snapshot = list(z.top())
    matching = collection_keys(z, project)
    relevant = [r for r in snapshot if set(r.get("collections", [])) & matching]
    idx = Index((r["key"], r) for r in snapshot)
    reuse = 0
    for _, row in project.selected():
        same, uncertain = idx.match(row["record"])
        if same and not uncertain:
            reuse += 1
    project.state["inventory"] = {"at": now(), "library_items": len(snapshot), "project_items": len(relevant),
                                  "known_matches": reuse, "local_writes": bool(z.server)}
    project.save()
    return project.state["inventory"], relevant


def collection_keys(z, project):
    collections = z.collections()
    matching = {c["key"] for c in collections if c["name"] == project.plan["project"] and not c.get("parentCollection")}
    while True:
        children = {c["key"] for c in collections if c.get("parentCollection") in matching}
        if not children - matching:
            break
        matching.update(children)
    return matching


def hierarchy(z, project, topics):
    root = z.collection(project.plan["project"])
    keys = [root]
    topic_keys = {}
    def ensure(topic_id):
        if topic_id not in topic_keys:
            topic = project.topics[topic_id]
            inherited = ensure(topic["parent"]) if topic.get("parent") else root
            topic_keys[topic_id] = z.collection(topic["name"], inherited)
        return topic_keys[topic_id]
    for topic in topics:
        keys.append(ensure(topic))
    return list(dict.fromkeys(keys))


def archive(project, sources, *, only_pdf=False, limit=80, take_pdf=True):
    with lock(ACCOUNT_LOCK / "zotero.lock"):
        return _archive(project, sources, Zotero(), only_pdf=only_pdf, limit=limit, take_pdf=take_pdf)


def _archive(project, sources, z, *, only_pdf=False, limit=80, take_pdf=True):
    project_binding(project, z, set_binding=True)
    existing = {r["key"]: r for r in z.top()}
    idx = Index(existing.items())
    sizes = project.cfg["pdf_max_mib"] * 1024**2
    count = 0
    queue = sorted(project.selected(), key=lambda pair: (
        bool(pair[1].get("archive_completed")), pair[1].get("pdf_attempt_at", "")
    ))
    for key, row in queue:
        if count >= limit:
            break
        same, unsure = idx.match(row["record"])
        current = row.get("zotero_key")
        if current and current in existing:
            if current not in same or len(same) != 1 or unsure:
                row["archive_failure"] = "Zotero item identity changed or multiple possible matches"
                project.save()
                continue
        elif current:
            row["archive_failure"] = "Previously mapped Zotero key is absent. Review user edits/deletions"
            project.save()
            continue
        elif len(same) == 1 and not unsure:
            current = same[0]
        elif same or unsure:
            row["archive_failure"] = "Possible Zotero duplicate needs review"
            project.save()
            continue
        if not current and only_pdf:
            continue
        is_new = key in project.state["created"]
        intent = project.state["intents"].get(key)
        if intent and current:
            possible = z.item(current)
            if intent["marker"] not in possible.get("extra", ""):
                row["archive_failure"] = "Ambiguous write: found item without this operation marker"
                project.save()
                continue
            is_new = True
            project.state["created"][key] = {"key": current, "batch": intent["batch"]}
            project.state["intents"].pop(key)
            project.save()
        elif intent:
            row["archive_failure"] = "Interrupted Zotero creation is unresolved. Inspect the library before clearing the intent"
            project.save()
            continue
        if not current:
            active_batch = project.state["batch"]
            consumed = sum(x["batch"] == active_batch for x in project.state["created"].values())
            reserved = sum(x["batch"] == active_batch for x in project.state["intents"].values())
            if consumed + reserved >= project.state["max_new"]:
                project.state["stop_reason"] = "Quantity Stop"
                continue
            try:
                collections = hierarchy(z, project, row["topics"])
                fields = z.item_fields(row["record"])
                marker = "SSLS import " + digest((project.state["project"] + key).encode())[:24]
                fields["extra"] = "\n".join(filter(None, (fields.get("extra"), marker)))
                payload = {"itemType": row["record"].get("itemType", "document"), **fields, "collections": collections,
                           "tags": [{"tag": "AI: " + row["screen"]["tier"]}] +
                                   [{"tag": "AI: " + ROLES[r]} for r in set(row["screen"].get("roles", [])) if r in ROLES]}
                # Ask before recording a create intent. Any timeout following a
                # submitted create stays unresolved until fresh inventory reconciles.
                if not z.token:
                    z.authorize()
                project.state["intents"][key] = {"marker": marker, "batch": active_batch, "at": now()}
                project.save()
                current = z.create("items", payload)
            except Problem as exc:
                row["archive_failure"] = str(exc)
                project.event("zotero_create_failure", id=key, reason=str(exc))
                break
            project.state["created"][key] = {"key": current, "batch": active_batch}
            project.state["intents"].pop(key)
            is_new = True
            idx.add(current, row["record"])
            existing[current] = {"key": current}
        elif not is_new:
            project.state["reused"][key] = current
        row["zotero_key"] = current
        row.pop("archive_failure", None)
        project.save()
        try:
            children = z.children(current)
            attached = z.existing_pdf(children, sizes)
            if only_pdf and attached and row.get("pdf_status") == "Available" and row.get("attachment") == attached:
                continue
            count += 1
            if not only_pdf:
                item = z.item(current)
                coll = hierarchy(z, project, row["topics"])
                fields = z.item_fields(row["record"])
                # Fill only absent bibliographic values. Preserve populated data
                # as well as all non-AI tags and existing notes/annotations.
                missing = {k: v for k, v in fields.items() if k not in {"extra", "creators"} and not item.get(k)}
                if item.get("itemType") != row["record"].get("itemType"):
                    missing = {}
                membership = list(dict.fromkeys(item.get("collections", []) + coll))
                if membership != item.get("collections", []):
                    missing["collections"] = membership
                z.patch(item, **missing)
            if attached:
                pending = project.root / "staged" / (key + ".pdf")
                if pending.is_file() and not pending.is_symlink() and z.existing_pdf(children, sizes, md5_file(pending)):
                    pending.unlink()
                row.update(pdf_status="Available", attachment=attached, pdf_failure=None)
                if not row.get("pdf_source"):
                    row.update(pdf_source="Zotero existing")
            elif take_pdf:
                row["pdf_attempt_at"] = now()
                project.save()
                try:
                    path = acquire(project, sources, key, row, sizes)
                except Problem as exc:
                    row.update(pdf_status="Missing", pdf_failure=str(exc))
                else:
                    att, uploaded = z.attach(current, path, sizes)
                    row.update(pdf_status="Available", attachment=att, pdf_failure=None)
                    project.event("pdf_verified", id=key, attachment=att, uploaded=uploaded, source=row.get("pdf_source"))
                    path.unlink()
            if row.get("pdf_status") in ("Missing", "Available"):
                z.pdf_tag(current, row["pdf_status"] == "Available")
            if not only_pdf:
                z.note(current, project.state["project"], row, [project.topics[t]["name"] for t in row["topics"]])
            row["archive_completed"] = True
            project.event("archive", id=key, zotero=current, created=is_new, pdf=row.get("pdf_status"))
        except (OSError, Problem) as exc:
            row["archive_failure"] = str(exc) if isinstance(exc, Problem) else type(exc).__name__
            project.event("archive_failure", id=key, reason=row["archive_failure"])
            break
    return count


def stage(project, sources, steps):
    """Verify OA copies while Zotero authorization is pending."""
    count = 0
    size = project.cfg["pdf_max_mib"] * 1024**2
    queue = sorted(project.selected(), key=lambda pair: (
        pair[1].get("pdf_status") == "Missing", pair[1].get("pdf_attempt_at", "")
    ))
    for key, row in queue:
        if count >= steps:
            break
        if row.get("pdf_status") in ("Available", "Staged"):
            continue
        if row.get("zotero_key"):
            # For a mapped item the normal archive path checks existing PDFs first.
            continue
        count += 1
        row["pdf_attempt_at"] = now()
        project.save()
        try:
            acquire(project, sources, key, row, size)
        except Problem as exc:
            row.update(pdf_status="Missing", pdf_failure=str(exc))
        project.event("stage", id=key, pdf=row.get("pdf_status"), reason=row.get("pdf_failure"))
    return count


def manual(project, *, write_pdf=False, filename=None, item=None, excerpt_title=None, confirm=None):
    inbox = project.root / "manual_downloads"
    if inbox.is_symlink() or not inbox.is_dir():
        raise Problem("Manual PDF directory must be a real project subdirectory")
    if bool(filename) != bool(item) or (excerpt_title is not None and not filename):
        raise Problem("Use --filename and --item together for a verified manual assignment")
    if confirm and not (write_pdf and filename):
        raise Problem("--confirm is only used when applying an explicit manual assignment")
    if excerpt_title is not None:
        excerpt_title = " ".join(excerpt_title.split())
        if not excerpt_title or len(excerpt_title) > 180:
            raise Problem("Provide a recognizable excerpt title of at most 180 characters")
    if filename:
        if Path(filename).name != filename or Path(filename).suffix.lower() != ".pdf":
            raise Problem("Use the basename of a PDF inside manual_downloads")
        key_ok(item)
        source = inbox / filename
        if not source.is_file() or source.is_symlink():
            prior = project.state["manual"].get(filename, {})
            if (prior.get("key") == item and prior.get("status") in ("archived", "archived_excerpt") and
                    prior.get("excerpt_title") == excerpt_title and prior.get("confirmation") == confirm and confirm):
                # A retry after a verified cleanup should not ask for the file again.
                return {filename: prior}
            raise Problem("The named PDF is not in the manual inbox")
        paths = [source]
    else:
        paths = sorted(inbox.iterdir())
    size = project.cfg["pdf_max_mib"] * 1024**2
    with lock(ACCOUNT_LOCK / "zotero.lock"):
        z = Zotero()
        project_binding(project, z, set_binding=write_pdf)
        library = {r["key"]: r for r in z.top()}
        scoped_collections = collection_keys(z, project)
        permitted = {k for k, item in library.items() if set(item.get("collections", [])) & scoped_collections}
        idx = Index(library.items())
        matches = {}
        for _, row in project.selected():
            same, uncertain = idx.match(row["record"])
            if len(same) == 1 and not uncertain and row.get("zotero_key") in (None, same[0]):
                permitted.add(same[0])
                matches.setdefault(same[0], []).append(row)
        if item and item not in permitted:
            raise Problem("Explicit Zotero parent is outside this project's collections and screened works")
        current_results = {}
        for path in paths:
            if path.suffix.lower() != ".pdf" or not path.is_file() or path.is_symlink():
                continue
            data = {}
            try:
                if path.stat().st_nlink != 1:
                    raise Problem("PDF has multiple hard links")
                original = path.stat()
                checksum = md5_file(path) if original.st_size <= size else None
                info = inspect(path, size)
                key = item or identify(info, library)
                if not key:
                    raise Problem("Zotero parent could not be uniquely matched using PDF and bibliographic evidence")
                if key not in permitted:
                    raise Problem("Unique Zotero match is outside the current project scope")
                if item and excerpt_title is None and (automatic := identify(info, library)) and automatic != item:
                    raise Problem("The PDF matches a different Zotero item")
                if item and excerpt_title is None and conflicts_with_work(info, library[key]):
                    raise Problem("PDF metadata conflicts with the selected Zotero work")
                if item and library[key].get("itemType") == "book":
                    front = parse("pdftotext", ["-f", "1", "-l", str(min(8, info["pages"])), str(path), "-"])
                    if not book_compatible(front[:18000], library[key]):
                        raise Problem("PDF contains evidence of a different edition")
                    if excerpt_title is None and (CHAPTER_COVER.search(front) or PREVIEW.search(front)):
                        raise Problem("This PDF is a chapter or sample. Select --excerpt-title for a verified excerpt")
                elif item and excerpt_title is None and PREVIEW.search(info["front"]):
                    raise Problem("This PDF is a preview. Select --excerpt-title for a verified excerpt")
                data = {"key": key, "title": info["title"], "pages": info["pages"], "md5": checksum}
                if excerpt_title is not None:
                    data["excerpt_title"] = excerpt_title
                if item:
                    confirmation = digest("\0".join((path.name, key, checksum, excerpt_title or "")).encode())[:16]
                    data["confirmation"] = confirmation
                    if write_pdf:
                        previous = project.state["manual"].get(path.name, {})
                        if (confirm != confirmation or previous.get("confirmation") != confirmation or
                                previous.get("status") not in ("assigned", "archived", "archived_excerpt")):
                            raise Problem("Preview this assignment and confirm the displayed file-and-item code before applying")
                if not write_pdf:
                    status = {**data, "status": "assigned" if item else "matched",
                              "reason": "Explicit assignment requires visual confirmation" if item else "Ready for Zotero attachment"}
                else:
                    att, uploaded = z.attach(key, path, size, verified_hash=checksum, excerpt_title=excerpt_title)
                    stored = z.item(att).get("linkMode") in ("imported_file", "imported_url")
                    if excerpt_title is None:
                        z.pdf_tag(key, True)
                        for row in matches.get(key, []):
                            row.update(zotero_key=key, pdf_status="Available", attachment=att, pdf_source="Manual", pdf_failure=None)
                    else:
                        for row in matches.get(key, []):
                            row["zotero_key"] = key
                            excerpts = row.setdefault("pdf_excerpt_attachments", [])
                            if att not in excerpts:
                                excerpts.append(att)
                            if row.get("pdf_status") != "Available":
                                row.update(pdf_status="Missing", pdf_failure="Verified excerpt stored. Complete text still missing.")
                    status = {**data, "status": "archived" if excerpt_title is None else "archived_excerpt",
                              "attachment": att, "uploaded": uploaded, "stored": stored}
                project.state["manual"][path.name] = current_results[path.name] = status
                if not write_pdf:
                    project.save()
                    continue
                project.event("manual_archive", filename=path.name, zotero=key, attachment=att,
                              uploaded=uploaded, stored=stored, excerpt=excerpt_title is not None)
                if not stored:
                    continue  # A same-file linked attachment might depend on the inbox copy.
                linked_paths = []
                for child in z.children(key):
                    if child.get("linkMode") == "linked_file" and child.get("contentType") == "application/pdf":
                        try:
                            linked_paths.append(z.attach_path(child["key"]))
                        except (OSError, Problem):
                            continue
                if any(link and link.resolve() == path.resolve() for link in linked_paths):
                    continue
                current = path.stat()
                if ((original.st_ino, original.st_dev, original.st_size, original.st_mtime_ns) ==
                        (current.st_ino, current.st_dev, current.st_size, current.st_mtime_ns) and
                        not path.is_symlink() and md5_file(path) == checksum):
                    path.unlink()
            except (OSError, Problem, ValueError) as exc:
                project.state["manual"][path.name] = current_results[path.name] = {
                    **data, "status": "review", "reason": str(exc) if isinstance(exc, Problem) else type(exc).__name__}
                project.save()
                if getattr(exc, "status", None) in (401, 403):
                    break
        return current_results


def ris(project):
    """Export only unmapped included items for an informed, manual import."""
    kind = {"journalArticle": "JOUR", "book": "BOOK", "bookSection": "CHAP", "report": "RPRT",
            "conferencePaper": "CPAPER", "preprint": "UNPB", "thesis": "THES"}
    out = project.root / "pending_zotero_import.ris"
    with atomic(out) as stream:
        for key, row in project.selected():
            if row.get("zotero_key") or key in project.state["intents"] or row.get("archive_failure", "").startswith("Possible Zotero duplicate"):
                continue
            r = row["record"]
            item_type = r.get("itemType")
            stream.write(f"TY  - {kind.get(item_type, 'GEN')}\n")
            container = r.get(VENUE_FIELDS.get(item_type, "venue")) or r.get("venue")
            start, end = r.get("pages"), None
            span = re.fullmatch(r"\s*([0-9]+)\s*[-–—]\s*([0-9]+)\s*", str(start or ""))
            if span and int(span[1]) <= int(span[2]):
                start, end = span.groups()
            fields = [("TI", r.get("title")), ("PY", r.get("date")), ("DO", primary_doi(r)),
                      ("JO" if item_type == "journalArticle" else "T2", container),
                      ("PB", r.get("publisher")), ("SN", r.get("ISBN")), ("VL", r.get("volume")),
                      ("IS", r.get("issue")), ("SP", start), ("EP", end), ("UR", r.get("url"))]
            for creator in r.get("creators", []):
                tag = "ED" if creator.get("creatorType") == "editor" else "AU"
                fields.append((tag, creator.get("name") or ", ".join(filter(None, (creator.get("lastName"), creator.get("firstName"))))))
            for tag, value in fields:
                if value:
                    stream.write(f"{tag}  - {' '.join(str(value).split())}\n")
            stream.write("ER  - \n\n")
    return str(out)
