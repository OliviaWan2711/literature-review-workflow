"""Local, versioned reading progress, source excerpts, and synthesis inputs."""
from copy import deepcopy
import hashlib
import html
import json
from pathlib import Path
import re
import tempfile
import unicodedata
import uuid

from common import Problem, atomic, chinese_output, digest, lock, now, read, write
from pdfs import book_compatible, conflicts_with_work, inspect, parse
from records import authors_line, classify, extra_ids, family, isbn_values, norm, primary_doi, year
from sources import ACCOUNT_LOCK
from zotero import Zotero, is_pdf_excerpt

DEPTHS = ("screening", "focused", "deep")
MODES = ("general", "research")
NOTE_FORMATS = ("standard", "outline")
FULL = "Full-text reviewed"
SECTION = "Relevant sections reviewed"
ABSTRACT = "Abstract only"
METADATA = "Metadata only"
MISSING = "Full text unavailable"
FAILED = "Extraction failed / requires verification"
KINDS = ("theory", "claim", "method", "review")
ROLES = ("support", "challenge", "qualification", "method")
EVIDENCE_ID = re.compile(r"\bE-[a-f0-9]{24}\b")
DEFAULT_LIBRARY = Path.home() / ".local/share/social-science-literature-search/reading"
FIELDS = ("title", "creators", "itemType", "date", "DOI", "ISBN", "edition", "ids", "extra",
          "venue", "publicationTitle", "bookTitle", "publisher", "volume", "issue", "pages", "repository",
          "institution", "conferenceName", "proceedingsTitle", "language", "abstractNote", "url")


def stable_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_value(value):
    return digest(stable_json(value).encode())


def file_hash(path, max_size):
    if not path.is_file() or path.stat().st_size > max_size:
        raise Problem("Source PDF is missing or exceeds the configured size limit")
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            checksum.update(block)
    return checksum.hexdigest()


def clean_record(data):
    if not isinstance(data, dict):
        raise Problem("Bibliographic metadata file is missing or must be a JSON object")
    rec = {k: data[k] for k in FIELDS if data.get(k)}
    if not isinstance(rec.get("title"), str) or not rec["title"].strip():
        raise Problem("Supply bibliographic metadata with a title")
    if not isinstance(rec.get("creators", []), list):
        raise Problem("creators must be a list")
    return rec


def work_id(record, zotero=None):
    if identifier := primary_doi(record):
        parts = ["doi", identifier, record.get("itemType") == "preprint"]
    elif record.get("itemType") == "book" and (numbers := isbn_values(record.get("ISBN"))):
        parts = ["isbn", sorted(numbers)]
    elif ids := extra_ids(record):
        parts = ["provider", sorted(ids.items())[0]]
    elif zotero:
        parts = ["zotero", zotero["server"], zotero["key"]]
    else:
        parts = ["bibliography", norm(record["title"]), norm(authors_line(record)),
                 year(record), record.get("edition"), record.get("itemType")]
    return "w-" + hash_value(parts)[:20]


def citation(record):
    venue = record.get("venue") or record.get("publicationTitle") or record.get("bookTitle") or record.get("publisher") or record.get("repository") or record.get("institution")
    volume = str(record.get("volume", ""))
    if record.get("issue"):
        volume += f'({record["issue"]})'
    issue = ", ".join(x for x in (volume, str(record.get("pages", ""))) if x)
    code = primary_doi(record) or record.get("ISBN", "")
    return ". ".join(str(s) for s in [authors_line(record), str(year(record) or record.get("date", "")),
                                     record["title"], venue, issue, code or record.get("url")] if s) + "."


def page_list(spec, total):
    found = set()
    for field in spec.split(","):
        hit = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", field)
        if not hit:
            raise Problem("Use 1-based PDF pages, e.g. 1-3,7")
        first, last = int(hit[1]), int(hit[2] or hit[1])
        if not 1 <= first <= last <= total:
            raise Problem("Page range exceeds the PDF")
        found.update(range(first, last + 1))
    return sorted(found)


def groups(pages):
    ranges = []
    for number in sorted(set(pages)):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ranges


def page_string(pages):
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in groups(pages))


def quote_normalize(value):
    value = unicodedata.normalize("NFKC", value).replace("\u00ad", "")
    return " ".join(value.split())


def visible_text(path, pages, layout=False):
    texts = {}
    for start, end in groups(pages):
        flags = ["-layout"] if layout else []
        text = parse("pdftotext", [*flags, "-enc", "UTF-8", "-f", str(start), "-l", str(end), str(path), "-"])
        pieces = text.split("\f")
        if len(pieces) != end - start + 2 or pieces[-1].strip():
            raise Problem("Poppler page boundaries could not be verified")
        texts.update((page, val.strip()) for page, val in zip(range(start, end + 1), pieces))
    return texts


def source_identity(path, record, pages):
    is_book = record.get("itemType") == "book"
    try:
        texts = visible_text(path, list(range(1, min(8 if is_book else 3, pages) + 1)))
    except Problem:
        return False
    title = norm(record["title"])
    authors = [family(c) for c in record.get("creators", []) if family(c)]
    identifier = primary_doi(record)
    front = "\n".join(texts.values())
    if is_book and not book_compatible(front, record, allow_ambiguous=True):
        raise Problem("PDF edition or ISBN conflicts with the selected book record")
    if not is_book and conflicts_with_work({"front": front, "subject": "", "title": ""}, record):
        raise Problem("PDF DOI conflicts with the selected record")
    searchable = norm(front)
    return bool(title and f" {title} " in f" {searchable} " and (
        (identifier and identifier in front.lower()) or
        any(f" {author} " in f" {searchable} " for author in authors)
    ))


def matches_quote(anchor, page):
    search = quote_normalize(anchor)
    if not search:
        return False
    # Treat line-end hyphenation as typography. Never reorder or join selections.
    alternatives = [page, re.sub(r"(?<=\w)-\n\s*(?=\w)", "", page),
                    re.sub(r"(?<=\w)-\n\s*(?=\w)", "-", page)]
    return any(search in quote_normalize(candidate) for candidate in alternatives)


def descriptors(z, item, attachment=None):
    if item["itemType"] in ("attachment", "note", "annotation"):
        raise Problem("Choose a bibliographic Zotero parent item")
    available = []
    for child in z.children(item["key"]):
        if child.get("contentType") != "application/pdf" or (attachment and child["key"] != attachment):
            continue
        try:
            if (p := z.attach_path(child["key"])) and p.is_file():
                available.append((child["key"], p, is_pdf_excerpt(child)))
        except Problem:
            continue
    if attachment and not available:
        raise Problem("Requested attachment is not a readable PDF of this Zotero item")
    zotero = {"key": item["key"], "server": z.server}
    options = [key for key, _, _ in available]
    preferred = [entry for entry in available if not entry[2]] or available
    if len(preferred) == 1:
        key, path, excerpt = preferred[0]
        zotero["attachment"] = key
        if excerpt:
            zotero["excerpt"] = True
        return path, zotero, options
    return None, zotero, options


class Reading:
    def __init__(self, project, library, config):
        self.project = project
        self.root = project / "reading"
        self.library = library
        self.config = config
        self.cfg = config["reading"]
        self.max_size = config["pdf_max_mib"] * 1024**2
        self.path = self.root / "reading_state.json"
        self.state = read(self.path, {"schema": 1, "project_id": uuid.uuid4().hex, "jobs": {}})
        if self.state.get("schema") != 1:
            raise Problem("Unsupported reading state schema")

    def save(self):
        write(self.path, self.state)

    def job(self, key):
        if key not in self.state["jobs"]:
            raise Problem("Unknown reading job; run status")
        return self.state["jobs"][key]

    def context(self, source=None):
        path = source or self.project / "research_context.md"
        if not path.is_file():
            raise Problem("Research mode needs a local research context file")
        raw = path.read_bytes()
        default = self.project / "research_context.md"
        if source and self.guided() and raw != default.read_bytes():
            raise Problem("Use the approved research context in a guided workflow. Propose a plan revision to change it.")
        if not raw.strip() or len(raw) > 512 * 1024:
            raise Problem("Research context is empty or exceeds 512 KiB")
        rev = digest(raw)
        target = self.root / "context" / (rev + ".md")
        if not target.exists():
            with atomic(target, binary=True) as out:
                out.write(raw)
        return rev

    def guided(self):
        return read(self.project / "workflow.json", {}).get("revision")

    def register(self, record, modes, depth, *, pdf=None, zotero=None, scope="unknown",
                 context=None, topics=(), options=(), priority=0, basis=None):
        record = clean_record(record)
        if basis is not None and basis not in (ABSTRACT, METADATA, MISSING, FAILED):
            raise Problem("Invalid initial evidence state")
        if pdf is not None and basis is not None:
            raise Problem("Choose a PDF or an explicit fallback evidence state")
        if zotero and zotero.get("excerpt"):
            scope = "excerpt"
        rev = self.context(context) if "research" in modes else None
        if rev:
            self.state["current_context"] = rev
        work = work_id(record, zotero)
        path = None
        pages = 0
        issue = ""
        if pdf:
            path = pdf.resolve()
            try:
                edition = file_hash(path, self.max_size)
                pages = inspect(path, self.max_size, strong=False)["pages"]
                available = True
                initial = None
            except Problem as exc:
                edition = "unreadable-" + hash_value(str(path))
                initial, available, issue = FAILED, False, str(exc)
        else:
            initial = basis or (FAILED if len(options) > 1 else MISSING)
            available = initial not in (MISSING, FAILED)
            if initial == ABSTRACT and not record.get("abstractNote"):
                raise Problem("Abstract-only reading requires an actual abstract")
            edition = "no-pdf-" + hash_value([initial, record.get("abstractNote", "")])
            if len(options) > 1:
                issue = "Multiple local PDFs; specify the exact Zotero attachment key"
        identity = bool(path and pages and source_identity(path, record, pages))
        output = []
        for mode in modes:
            ctx = rev if mode == "research" else None
            key = "r-" + hash_value([work, edition, mode, depth, scope, ctx, self.state["project_id"] if ctx else None])[:24]
            jobs = self.state["jobs"]
            if key in jobs:
                job = jobs[key]
                job["topics"] = sorted(set(job["topics"]) | set(topics))
                if job["state"] != "complete":
                    job["record"] = record
                if path:
                    job["pdf"] = str(path)
                    job["identity_verified"] = identity or job.get("identity_verified", False)
                if zotero:
                    job["zotero"] = zotero
            else:
                job = {"id": key, "work": work, "record": record, "mode": mode, "depth": depth,
                       "edition": edition, "pdf": str(path) if path else None, "page_count": pages,
                       "scope": scope, "basis": initial, "identity_verified": identity, "state": "queued" if available else "blocked",
                       "context": ctx, "topics": sorted(set(topics)), "priority": priority, "zotero": zotero,
                       "attachments": list(options), "faults": [issue] if issue else [], "seen": {},
                       "checkpoints": {}, "rendered": [], "created_at": now()}
                if mode == "general" and not initial:
                    self.reuse_general(job)
                jobs[key] = job
            output.append(self.brief(job))
        self.save()
        return output

    def general_root(self, job):
        return self.library / job["work"] / job["edition"]

    def preferred_format(self, job, basis):
        if job["depth"] == "deep" and basis in (FULL, SECTION):
            return self.cfg.get("deep_output", "outline")
        return "standard"

    def reuse_general(self, job):
        root = self.general_root(job)
        if not root.is_dir():
            return
        for depth in reversed(DEPTHS[DEPTHS.index(job["depth"]):]):
            candidates = list((root / depth).glob("*/note.json"))
            for path in sorted(candidates, key=lambda item: item.stat().st_mtime, reverse=True):
                entry = read(path, {})
                output_format = entry.get("output_format", "standard")
                if self.preferred_format(job, entry.get("basis")) == "outline" and output_format != "outline":
                    continue
                if entry.get("edition") == job["edition"] and entry.get("work") == job["work"] and entry.get("basis") in (FULL, SECTION) and (
                    job["scope"] != "complete" or job["depth"] != "deep" or entry["basis"] == FULL
                ) and path.with_name("note.md").is_file():
                    job.update(state="complete", artifact=str(path.parent), reused=True, basis=entry["basis"],
                               output_format=output_format)
                    return

    def brief(self, job):
        data = {k: job.get(k) for k in ("id", "work", "mode", "depth", "edition", "page_count", "basis", "state",
                                               "topics", "artifact", "reused", "attachments", "faults", "identity_verified")}
        data["title"] = job["record"]["title"]
        if job["state"] == "complete":
            data["output_format"] = job.get("output_format", "standard")
        reviewed = self.reviewed(job)
        if not reviewed and job.get("reused"):
            reviewed = read(Path(job["artifact"]) / "note.json", {}).get("coverage", [])
        data["reviewed_pages"] = page_string(reviewed)
        data["context_path"] = str(self.root / "context" / (job["context"] + ".md")) if job["context"] else None
        return data

    def source(self, job):
        if not job["pdf"] or not job["page_count"]:
            raise Problem("This job has no verified readable PDF")
        p = Path(job["pdf"])
        if file_hash(p, self.max_size) != job["edition"]:
            raise Problem("PDF bytes changed or moved. Register the source again as a new edition")
        return p

    def current_jobs(self):
        latest = self.state.get("current_context")
        active = None
        if self.guided():
            context = self.project / "research_context.md"
            latest = digest(context.read_bytes())
            plan = read(self.project / "research_map.json", {})
            active = {topic["id"] for topic in plan.get("topics", []) if topic.get("active", True)}
        if not latest:
            latest = next((j["context"] for j in reversed(list(self.state["jobs"].values())) if j["context"]), None)
        return [job for job in self.state["jobs"].values()
                if (not job["context"] or job["context"] == latest)
                and (active is None or not job["topics"] or active.intersection(job["topics"]))]

    def adopt(self, job, original):
        if job["state"] == "complete" or not (job["work"] == original["work"] and job["edition"] == original["edition"]):
            raise Problem("Reuse checkpoints only for an unfinished job and identical PDF bytes")
        self.source(job)
        checkpoints = original["checkpoints"]
        if original.get("artifact") and not checkpoints:
            saved = read(Path(original["artifact"]) / "note.json", {})
            checkpoints = {hash_value([c["section"], c["pages"]])[:16]: c
                           for c in saved.get("checkpoints", [])}
        if not checkpoints:
            raise Problem("The source job has no reviewed checkpoints")
        for key, segment in checkpoints.items():
            job["checkpoints"].setdefault(key, deepcopy(segment))
            for page in segment["pages"]:
                job["seen"].setdefault(str(page), {"quality": "text", "layout": False})
            job["rendered"] = sorted(set(job["rendered"]) | set(segment["visual_checked"]))
        if original.get("identity_verified"):
            job["identity_verified"] = True
        job["state"] = "reading"
        self.save()
        return self.brief(job)

    def reviewed(self, job):
        return {p for c in job["checkpoints"].values() for p in c["pages"]}

    def pages(self, job, spec, layout):
        pages = page_list(spec, job["page_count"])
        if len(pages) > self.cfg["max_pages_per_extract"]:
            raise Problem("Page request exceeds max_pages_per_extract")
        try:
            texts = visible_text(self.source(job), pages, layout)
        except Problem as exc:
            job["faults"] = list(dict.fromkeys([*job["faults"], str(exc)]))
            if job["state"] != "complete":
                job["state"] = "blocked"
            self.save()
            raise
        if sum(len(text) for text in texts.values()) > self.cfg["max_chars_per_extract"]:
            raise Problem("Text batch exceeds max_chars_per_extract; request fewer pages or render a page")
        result = []
        for page, text in texts.items():
            quality = "needs verification" if sum(c.isalnum() for c in text) < self.cfg["min_text_chars"] or "\ufffd" in text else "text"
            job["seen"][str(page)] = {"quality": quality, "layout": layout}
            result.append({"pdf_page": page, "quality": quality, "text": text})
        if job["state"] != "complete":
            job["state"] = "reading"
        self.save()
        return result

    def render(self, job, page, dest):
        page_list(str(page), job["page_count"])
        source = self.source(job)
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder) / "page"
            parse("pdftoppm", ["-singlefile", "-r", "144", "-f", str(page), "-l", str(page),
                              "-png", str(source), str(temp)])
            with atomic(dest, binary=True) as out:
                out.write(temp.with_suffix(".png").read_bytes())
        job["rendered"] = sorted(set(job["rendered"] + [page]))
        self.save()
        return {"image": str(dest), "pdf_page": page}

    def checkpoint(self, job, data):
        section = data["section"].strip()
        summary = data["summary"].strip()
        if not section or not summary:
            raise Problem("Checkpoint requires a section label and reading notes")
        pages = page_list(data["pages"], job["page_count"])
        visual = set(data.get("visual_checked", []))
        if visual - set(pages) or visual - set(job["rendered"]) or (visual and not data.get("visual_note")):
            raise Problem("Render and inspect visual pages, then record what was visually verified")
        if any(p not in visual and job["seen"].get(str(p), {}).get("quality") != "text" for p in pages):
            raise Problem("Extract and review each page, or inspect its rendered image")
        if data.get("identity_checked"):
            if not visual or not (visual & {1, 2, 3}):
                raise Problem("For manual source identity review, render the title page and verify title, authors and edition")
            source_identity(self.source(job), job["record"], job["page_count"])
            job["identity_verified"] = True
        value = {"section": section, "pages": pages, "summary": summary,
                 "visual_checked": sorted(visual), "visual_note": data.get("visual_note"),
                 "identity_checked": bool(data.get("identity_checked"))}
        key = hash_value([section, pages])[:16]
        job["checkpoints"][key] = value
        if job["state"] != "complete":
            job["state"] = "reading"
        self.save()
        return value

    def evidence(self, job, rows):
        verified = self.reviewed(job)
        checked = {p for c in job["checkpoints"].values() for p in c["visual_checked"]}
        path = self.source(job) if rows else None
        if rows:
            self.check_identity(job, path)
        cache = {}
        readings = {}
        refs = {}
        required = ("section", "explanation_zh", "context", "supports", "limits")
        required_project = ("project_target", "why_cite", "use_at")
        allowed = ("section", "explanation_zh", "context", "supports", "limits", "printed_page",
                   "role", "project_target", "why_cite", "use_at", "source_idea", "source_quote",
                   "secondary_source", "table_figure", "kind")
        for row in rows:
            if any(not isinstance(row.get(field), str) or not row[field].strip() for field in required):
                raise Problem("Evidence requires section, explanation_zh, context, supports and limits")
            if job["mode"] == "research" and any(not row.get(x) for x in required_project):
                raise Problem("Project evidence requires project_target, why_cite and use_at")
            if row.get("role") not in ROLES or row.get("kind", "claim") not in KINDS:
                raise Problem("Invalid evidence role or kind")
            if not isinstance(row.get("pdf_page"), int) or row["pdf_page"] not in verified:
                raise Problem("Evidence page is outside the reviewed scope")
            page = row["pdf_page"]
            if row.get("printed_page") and not row.get("printed_verified"):
                raise Problem("Printed page must be checked against the source")
            if row.get("table_figure") and page not in checked:
                raise Problem("Render and visually verify cited tables and figures")
            if row.get("secondary") and not row.get("secondary_source"):
                raise Problem("Secondary citation requires the original source as given in the paper")
            if bool(row.get("source_quote")) == bool(row.get("source_idea")):
                raise Problem("Use either exact source_quote or faithful source_idea")
            anchor = row.get("source_quote") or row.get("anchor")
            if anchor:
                if len(anchor) > 300:
                    raise Problem("Use a shorter source anchor")
                if page not in cache:
                    try:
                        cache[page] = [visible_text(path, [page], layout)[page] for layout in (False, True)]
                    except Problem:
                        cache[page] = []
                if not any(matches_quote(anchor, text) for text in cache[page]):
                    raise Problem(f"Anchor could not be verified on PDF page {page}; use a verified paraphrase for visual text")
            elif not row.get("source_idea") or page not in checked or not row.get("visual_locator"):
                raise Problem("Provide a text anchor or visually verified paraphrase with a pinpoint locator")
            locator = row.get("visual_locator") if not anchor else quote_normalize(anchor)
            eid = "E-" + hash_value([job["work"], job["edition"], page, locator])[:24]
            shaped = {field: row[field] for field in allowed if row.get(field)}
            shaped.update(id=eid, work=job["work"], edition=job["edition"], pdf_page=page,
                          citation=citation(job["record"]), secondary=bool(row.get("secondary_source")),
                          verification="exact on page" if anchor else "visual paraphrase",
                          visual_locator=row.get("visual_locator"), kind=row.get("kind", "claim"))
            if eid in readings and readings[eid] != shaped:
                raise Problem("Combine duplicate evidence with conflicting interpretation")
            readings[eid] = shaped
            if ref := row.get("ref"):
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,36}", ref) or (ref in refs and refs[ref] != eid):
                    raise Problem("Evidence ref must be a unique short identifier")
                refs[ref] = eid
        quote_words = sum(max(len(e.get("source_quote", "").split()), sum(
            "\u3400" <= c <= "\u9fff" for c in e.get("source_quote", "")
        )) for e in readings.values())
        if quote_words > min(25, self.cfg["max_quote_words"]):
            raise Problem("Combined quotations exceed the short-excerpt limit; use paraphrases")
        return list(readings.values()), refs

    def check_identity(self, job, path):
        identity = source_identity(path, job["record"], job["page_count"])
        if not job.get("identity_verified") and not identity:
            raise Problem("PDF identity not verified against the bibliography; inspect the title page and record identity_checked")
        job["identity_verified"] = True

    def finalize(self, job, body, rows, basis, *, revise=False, output_format="standard"):
        if output_format not in NOTE_FORMATS:
            raise Problem("Unknown reading note format")
        if job["state"] == "complete" and not revise:
            if output_format == "outline" and job.get("output_format", "standard") != "outline":
                raise Problem("The saved note is in standard format. Publish the expanded outline with --revise")
            return self.brief(job)
        if not body.strip():
            raise Problem("Reading note is empty")
        if output_format == "outline" and not (
            re.search(r"(?m)^[-*] \S", body) and re.search(r"(?m)^ {2,}[-*] \S", body)
        ):
            raise Problem("An outline needs top-level bullets and indented sub-bullets")
        coverage = self.reviewed(job)
        if basis in (FULL, SECTION):
            self.check_identity(job, self.source(job))
            if not coverage:
                raise Problem("Save actual reading checkpoints before claiming any full-text review")
            if basis == FULL and (job["scope"] != "complete" or len(coverage) != job["page_count"]):
                raise Problem("Full-text reviewed requires a complete source and every PDF page checked")
            if not rows and (job["depth"] != "screening" or job["mode"] == "research"):
                raise Problem("Focused/deep or research reading requires traceable evidence")
        elif rows or coverage:
            raise Problem("Fallback notes cannot publish full-text evidence or conceal a reviewed scope")
        if basis == ABSTRACT and not job["record"].get("abstractNote"):
            raise Problem("Abstract-only status requires an actual abstract")
        if basis == MISSING and job["page_count"]:
            raise Problem("A local readable PDF exists; report the actual reading status")
        evidence, refs = self.evidence(job, rows)
        if set(re.findall(r"\{\{([a-zA-Z0-9_-]+)\}\}", body)) - refs.keys():
            raise Problem("Unresolved evidence reference in note")
        for label, eid in refs.items():
            body = body.replace("{{" + label + "}}", eid)
        note = {"schema": 1, "mode": job["mode"], "depth": job["depth"], "work": job["work"], "id": job["id"],
                "edition": job["edition"], "basis": basis, "context": job["context"], "record": job["record"],
                "coverage": sorted(coverage), "page_count": job["page_count"], "topics": job["topics"],
                "checkpoints": list(job["checkpoints"].values()), "evidence_count": len(evidence)}
        if output_format == "outline":
            note["output_format"] = output_format
        artifact_id = hash_value([note, body, evidence])[:24]
        folder = (self.general_root(job) / job["depth"] if job["mode"] == "general" else
                  self.root / "project_notes" / job["id"]) / artifact_id
        with lock(folder.parent / ".write.lock"):
            if not (folder / "note.json").exists():
                zh = chinese_output(self.config, body)
                label, format_name, pages, none, unknown = (
                    ("结构化证据", "输出格式：分层提纲", "PDF 已读范围", "无", "未知") if zh else
                    ("Structured evidence", "Format: nested outline", "PDF pages reviewed", "none", "unknown"))
                evidence_link = f" | [{label}](evidence.json)" if evidence else ""
                format_line = f"{format_name}  \n" if output_format == "outline" else ""
                summary = (
                    f'# {job["record"]["title"]}\n\n{citation(job["record"])}\n\n'
                    f'**{job["mode"]} · {job["depth"]} · {basis}**  \n'
                    f"{format_line}"
                    f'{pages} {page_string(coverage) or none} / {job["page_count"] or unknown}'
                    f'{evidence_link}\n\n'
                )
                with atomic(folder / "note.md") as stream:
                    stream.write(summary + body.strip() + "\n")
                if evidence:
                    write(folder / "evidence.json", evidence)
                write(folder / "note.json", {**note, "created_at": now(), "artifact": artifact_id,
                                              "source": {"pdf": job.get("pdf"), "zotero": job.get("zotero"),
                                                         "identity_verified": bool(job.get("identity_verified"))}})
        job.update(state="complete", basis=basis, artifact=str(folder), reused=False, output_format=output_format)
        self.save()
        return self.brief(job)

    def materials(self, topics=(), include_stale=False):
        jobs = self.state["jobs"].values() if include_stale else self.current_jobs()
        for job in jobs:
            artifact = job.get("artifact")
            if not artifact or (topics and not set(topics).intersection(job["topics"])):
                continue
            folder = Path(artifact)
            if not (folder / "note.md").is_file():
                continue
            evidence = read(folder / "evidence.json", [])
            yield job, folder, evidence

    def search(self, words, topics, kind=None, *, atlas=False):
        # Keep project interpretation over general notes if both cite the same passage.
        unique = {}
        notes = {}
        terms = [s for word in words for s in norm(word).split()]
        for job, path, evidence in self.materials(topics):
            notes[str(path / "note.md")] = {"path": str(path / "note.md"), "work": job["work"],
                                          "mode": job["mode"], "basis": job["basis"], "topics": job["topics"]}
            for entry in evidence:
                if kind and entry["kind"] != kind:
                    continue
                if not all(t in norm(stable_json(entry)) for t in terms):
                    continue
                if entry["id"] not in unique or job["mode"] == "research":
                    unique[entry["id"]] = {**entry, "note": str(path / "note.md"),
                                            "source_pdf": job["pdf"], "topics": job["topics"]}
        if atlas:
            return {"notes": list(notes.values()), "evidence": list(unique.values())}
        return list(unique.values())

    def synthesis(self, kind, topics, body):
        package = self.search([], topics, "method" if kind == "method" else None, atlas=True)
        pool = {e["id"]: e for e in package["evidence"]}
        ids = list(dict.fromkeys(EVIDENCE_ID.findall(body)))
        if not ids or set(ids) - pool.keys():
            raise Problem("Synthesis must cite valid Evidence IDs from the selected reading scope")
        if len({pool[e]["work"] for e in ids}) < 2:
            raise Problem("Cross-work synthesis needs evidence from at least two distinct works")
        folder = self.root / "synthesis"
        stamp = hash_value([kind, sorted(set(topics)), body, [pool[e]["note"] for e in ids]])[:16]
        out = folder / (kind + "-" + stamp + ".md")
        if not out.exists():
            zh = chinese_output(self.config, body)
            entries = ["\n## 证据索引\n" if zh else "\n## Evidence index\n"]
            for eid in ids:
                item = pool[eid]
                page = item.get("printed_page")
                at = (f"印刷页 {page}，" if zh else f"printed p. {page}, ") if page else ""
                pdf = f'PDF 第 {item["pdf_page"]} 页' if zh else f'PDF p. {item["pdf_page"]}'
                label = "阅读笔记" if zh else "Reading note"
                entries.append(f'- {eid} · {item["citation"]} {at}{pdf} · [{label}](<{item["note"]}>)')
            with atomic(out) as stream:
                stream.write(body.strip() + "\n" + "\n".join(entries) + "\n")
        return {"path": str(out), "evidence": ids, "works": len({pool[e]["work"] for e in ids})}

    def sync(self, job):
        if not job.get("artifact") or not job.get("zotero"):
            raise Problem("Sync needs a completed note and the original Zotero parent")
        if job["basis"] not in (FULL, SECTION):
            raise Problem("Only full-text or section-reviewed reading notes can be synced")
        with lock(ACCOUNT_LOCK / "zotero.lock"):
            z = Zotero()
            target = job["zotero"]
            if not z.server or z.server != target["server"]:
                raise Problem("Zotero library changed; check the intended parent")
            item = z.item(target["key"])
            if classify(item, job["record"]) != "same" and clean_record(item) != job["record"]:
                raise Problem("Zotero parent identity changed; check before syncing")
            folder = Path(job["artifact"])
            artifact = read(folder / "note.json")["artifact"]
            marker = f'SSLS reading {artifact}'
            children = z.children(item["key"])
            for child in children:
                if child.get("itemType") == "note" and marker in child.get("note", ""):
                    job.setdefault("synced", {})[artifact] = child["key"]
                    if artifact in job.get("sync_intents", []):
                        job["sync_intents"].remove(artifact)
                    self.save()
                    return {"key": child["key"], "created": False}
            if key := job.get("synced", {}).get(artifact):
                raise Problem(f"Previously synced note {key} was removed or edited; review in Zotero")
            if artifact in job.get("sync_intents", []):
                raise Problem("Prior Zotero write is unconfirmed; verify the parent before retrying")
            text = (folder / "note.md").read_text()
            if len(text) > 48_000:
                raise Problem("Use the local Markdown version for this long reading note")
            body = "<h2>AI Academic Reading</h2>" + "".join(
                f'<p>{html.escape(block).replace(chr(10), "<br>")}</p>' for block in text.split("\n\n") if block.strip()
            )
            if evidence := read(folder / "evidence.json", []):
                body += "<h3>Citation Evidence</h3><ul>"
                for entry in evidence:
                    locator = f'PDF {entry["pdf_page"]}'
                    if entry.get("printed_page"):
                        locator += f' · printed {entry["printed_page"]}'
                    summary = f'{entry["id"]} · {locator} · {entry["explanation_zh"]} · {entry["limits"]}'
                    body += f'<li>{html.escape(summary)}</li>'
                body += "</ul>"
            if not z.token:
                z.authorize()
            job.setdefault("sync_intents", []).append(artifact)
            self.save()
            new = z.create("items", {"itemType": "note", "parentItem": item["key"], "note": body + f"<p>{marker}</p>"})
            job["sync_intents"].remove(artifact)
            job.setdefault("synced", {})[artifact] = new
            self.save()
            return {"key": new, "created": True}
