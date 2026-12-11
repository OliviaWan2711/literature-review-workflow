"""Zotero 10 official Local API, personal library only."""
import hashlib
import html
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlencode, urlsplit

from common import APP, HOME, Problem, HTTPProblem, atomic, credential_file, digest, endpoint, json_request, request
from pdfs import inspect, md5_file
from records import primary_doi, extra_ids, landing

BASE = "http://127.0.0.1:23119"
LIB = "/api/users/0"
KEY = re.compile(r"^[A-Z0-9]{8}$")
PDF_TAGS = {"AI: PDF Missing", "AI: PDF Available"}
EXCERPT_TITLE = "AI: PDF Excerpt"
ROLES = {"theory": "Theory", "empirical": "Empirical", "methods": "Methods", "review": "Review"}
VENUE_FIELDS = {"journalArticle": "publicationTitle", "bookSection": "bookTitle", "conferencePaper": "proceedingsTitle",
                "report": "institution", "preprint": "repository", "thesis": "university"}


def key_ok(key):
    if not KEY.fullmatch(key or ""):
        raise Problem("Invalid Zotero item or collection key")
    return key


def is_pdf_excerpt(child):
    title = child.get("title") or ""
    return title == EXCERPT_TITLE or title.startswith((EXCERPT_TITLE + " — ", "节选｜"))


class Zotero:
    def __init__(self):
        _, headers = request(BASE + "/api/")
        self.server = headers.get("Zotero-Server-ID")
        self.schema = headers.get("Zotero-Schema-Version")
        self.token = ""
        self.token_file = HOME / f"zotero-{digest((self.server or '').encode())[:16]}.key"
        if self.server and self.token_file.exists():
            self.token = credential_file(self.token_file)
        self.templates = {}
        self.collection_list = None

    def headers(self):
        headers = {"Zotero-API-Version": "3"}
        if self.server:
            headers["Zotero-Server-ID"] = self.server
        if self.token:
            headers["Zotero-API-Key"] = self.token
        return headers

    def authorize(self):
        if not self.server:
            raise Problem("This Zotero release has no documented local write support")
        key, _ = json_request(BASE + "/api/local/authorize", method="POST",
                              headers={**self.headers(), "Content-Type": "application/json"},
                              data=json.dumps({"appName": APP}).encode(), timeout=110)
        self.token = key.get("key", "")
        if not self.token:
            raise Problem("Zotero authorization returned no key")
        if key.get("remember"):
            try:
                with atomic(self.token_file) as stream:
                    stream.write(self.token)
            except OSError:
                # The current operation can still proceed with the in-memory key.
                return {"remembered": True, "saved_locally": False}
        return {"remembered": bool(key.get("remember")), "saved_locally": bool(key.get("remember"))}

    def read(self, path, params=None):
        return json_request(endpoint(BASE, path, params), headers=self.headers())[0]

    def pages(self, path, params=None):
        start = 0
        while True:
            rows = self.read(path, {**(params or {}), "limit": 100, "start": start})
            if not isinstance(rows, list):
                raise Problem("Invalid Zotero list response")
            yield from rows
            if len(rows) < 100:
                break
            start += len(rows)

    def collections(self):
        if self.collection_list is None:
            self.collection_list = [o["data"] for o in self.pages(LIB + "/collections")]
        return self.collection_list

    def top(self, collection=None):
        prefix = LIB if not collection else LIB + "/collections/" + key_ok(collection)
        yield from (obj["data"] for obj in self.pages(prefix + "/items/top")
                    if obj.get("data", {}).get("itemType") not in ("attachment", "note", "annotation"))

    def children(self, key):
        return [obj["data"] for obj in self.pages(LIB + "/items/" + key_ok(key) + "/children")]

    def item(self, key):
        return self.read(LIB + "/items/" + key_ok(key))["data"]

    def write(self, path, method, data, extra=None, form=False):
        if not self.token:
            self.authorize()
        content_type = "application/x-www-form-urlencoded" if form else "application/json"
        body = urlencode(data).encode() if form else json.dumps(data, ensure_ascii=False).encode()
        for attempt in range(2):
            try:
                return json_request(BASE + path, method=method, data=body,
                                    headers={**self.headers(), "Content-Type": content_type, **(extra or {})})[0]
            except HTTPProblem as exc:
                if exc.status != 401 or attempt:
                    raise
                self.token = ""
                self.authorize()

    def create(self, resource, payload):
        # The stable application marker and fresh inventory are the recovery
        # mechanism after lost responses. An immediate request retry uses the
        # same payload and token only on documented 401 (no write executed).
        result = self.write(LIB + "/" + resource, "POST", [payload])
        success = (result.get("success") or {}).get("0")
        if not success:
            failure = (result.get("failed") or {}).get("0", {})
            raise Problem(f"Zotero {resource} creation failed (code {failure.get('code', 'unknown')})")
        return key_ok(success)

    def collection(self, name, parent=False):
        matches = [c for c in self.collections()
                   if c.get("name") == name and (c.get("parentCollection") or False) == parent]
        if len(matches) > 1:
            raise Problem("Multiple Zotero collections share the requested name and parent")
        if matches:
            return matches[0]["key"]
        payload = {"name": name, "parentCollection": parent}
        key = self.create("collections", payload)
        self.collection_list.append({**payload, "key": key})
        return key

    def patch(self, item, **fields):
        if fields:
            self.write(LIB + "/items/" + key_ok(item["key"]), "PATCH", fields,
                       {"If-Unmodified-Since-Version": str(item["version"])})

    def template(self, item_type, **kwargs):
        if item_type not in self.templates:
            self.templates[item_type] = {r["field"] for r in self.read("/api/itemTypeFields", {"itemType": item_type})}
        return self.templates[item_type]

    def item_fields(self, record):
        item_type = record.get("itemType") or "document"
        if item_type not in set(VENUE_FIELDS) | {"book", "document", "dataset"}:
            raise Problem("Manually verify the Zotero item type")
        template = self.template(item_type)
        fields = {k: str(record[k]) for k in template
                  if k in record and k not in ("creators", "url", "DOI", "itemType", "extra", "tags", "collections")}
        ids = extra_ids(record)
        if d := primary_doi(record):
            if "DOI" in template:
                fields["DOI"] = d
            else:
                ids["DOI"] = d
        lines = [f"{k}: {ids[k]}" for k in ("OpenAlex", "Semantic Scholar", "DOI") if ids.get(k) and k != "DOI"]
        if "DOI" in ids and "DOI" not in template:
            lines.append("DOI: " + ids["DOI"])
        if lines:
            fields["extra"] = "\n".join(lines)
        if "url" in template and (link := landing(record)):
            fields["url"] = link
        if (venue := VENUE_FIELDS.get(item_type)) in template and record.get("venue"):
            fields[venue] = record["venue"]
        if record.get("creators"):
            valid = {c["creatorType"] for c in self.read("/api/itemTypeCreatorTypes", {"itemType": item_type})}
            fields["creators"] = [c for c in record["creators"] if c.get("creatorType") in valid]
        return fields

    def attach_path(self, key):
        payload, _ = request(BASE + LIB + "/items/" + key_ok(key) + "/file/view/url", headers=self.headers())
        target = urlsplit(payload.decode().strip())
        if target.scheme != "file" or target.netloc not in ("", "localhost"):
            raise Problem("Zotero attachment did not resolve to a local file")
        path = Path(unquote(target.path))
        return path if path.is_absolute() else None

    def existing_pdf(self, children, limit, expected_hash=None, *, include_excerpts=False):
        for child in children:
            if child.get("itemType") != "attachment" or child.get("contentType") != "application/pdf":
                continue
            if not include_excerpts and is_pdf_excerpt(child):
                continue
            try:
                path = self.attach_path(child["key"])
                if path and (not expected_hash or md5_file(path) == expected_hash):
                    inspect(path, limit, strong=False)
                    return child["key"]
            except (Problem, OSError):
                continue
        return None

    def attach(self, key, path, limit, verified_hash=None, *, excerpt_title=None):
        checksum = md5_file(path)
        if verified_hash is not None and checksum != verified_hash:
            raise Problem("The PDF changed after being verified")
        children = self.children(key)
        excerpt = excerpt_title is not None
        if existing := self.existing_pdf(children, limit, checksum, include_excerpts=True):
            if is_pdf_excerpt(next(child for child in children if child["key"] == existing)) != excerpt:
                raise Problem("This identical attachment is already classified as a different reading scope")
            return existing, False
        if not excerpt and self.existing_pdf(children, limit):
            raise Problem("Another readable PDF is present. Keep the staged copy for edition review")
        name = f"Literature-{checksum[:12]}.pdf"
        title = EXCERPT_TITLE + " — " + excerpt_title if excerpt else "AI: Full Text"
        pending = [c for c in children if c.get("itemType") == "attachment" and c.get("filename") == name
                   and (is_pdf_excerpt(c) if excerpt else c.get("title") == title) and
                   c.get("linkMode") == "imported_file"]
        if len(pending) > 1:
            raise Problem("Multiple attachment placeholders require review")
        if pending and pending[0].get("md5") not in (None, "", checksum):
            raise Problem("Existing attachment has changed")
        attached = pending[0]["key"] if pending else self.create("items", {
            "itemType": "attachment", "parentItem": key, "linkMode": "imported_file",
            "title": title, "filename": name, "contentType": "application/pdf"
        })
        route = LIB + "/items/" + key_ok(attached) + "/file"
        condition = {"If-None-Match": "*"}
        grant = self.write(route, "POST", {"md5": checksum, "filename": name, "filesize": path.stat().st_size,
                                         "mtime": int(path.stat().st_mtime * 1000)}, condition, form=True)
        if not grant.get("exists"):
            url = urlsplit(grant.get("url", ""))
            upload = grant.get("uploadKey", "")
            if not (url.scheme == "http" and url.netloc in ("127.0.0.1:23119", "localhost:23119")
                    and re.fullmatch(r"/api/local/uploads/[A-Za-z0-9_-]+", url.path)
                    and not url.query and not url.fragment and upload and url.path.endswith("/" + upload)
                    and not grant.get("prefix") and not grant.get("suffix")):
                raise Problem("Unexpected Zotero local upload URL or protocol")
            payload = path.read_bytes()
            if len(payload) > limit or hashlib.md5(payload, usedforsecurity=False).hexdigest() != checksum:
                raise Problem("Attachment changed or exceeded size limit")
            request(BASE + url.path, method="POST", headers={"Content-Type": grant.get("contentType", "application/octet-stream")},
                    data=payload)
            self.write(route, "POST", {"upload": upload}, condition, form=True)
        if self.existing_pdf(self.children(key), limit, checksum, include_excerpts=excerpt) != attached:
            raise Problem("Zotero PDF attachment could not be verified")
        return attached, True

    def pdf_tag(self, key, available):
        item = self.item(key)
        tags = item.get("tags", [])
        new = [t for t in tags if t["tag"] not in PDF_TAGS - {("AI: PDF Available" if available else "AI: PDF Missing")}]
        tag = "AI: PDF Available" if available else "AI: PDF Missing"
        if not any(t["tag"] == tag for t in new):
            new.append({"tag": tag})
        if new != tags:
            self.patch(item, tags=new)

    def note(self, key, project, row, topics):
        marker = "SSLS project " + digest(project.encode())[:20]
        if any(marker in c.get("note", "") for c in self.children(key)):
            return
        screening = row["screen"]
        pairs = [
            ("Research topics", "; ".join(topics)), ("Screening tier", screening["tier"]),
            ("Reason for inclusion", screening["reason"]), ("Research value", screening.get("value", screening["reason"])),
            ("Research role", " / ".join(screening.get("roles", []))),
            ("Search paths", "; ".join(str(x) for x in row.get("paths", []))),
            ("Screening basis", screening["basis"]), ("Full-text status", row.get("pdf_status", "Pending")),
            ("Full-text version", row.get("pdf_version", "unknown"))
        ]
        body = "<h2>AI Literature Screening Note</h2>" + "".join(
            f"<p><strong>{html.escape(label)}</strong> {html.escape(value)}</p>" for label, value in pairs if value
        )
        self.create("items", {"itemType": "note", "parentItem": key, "note": body + f"<p>{marker}</p>"})
