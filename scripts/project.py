"""Persistent project plan, breadth-aware query queue, and concise reports."""
from collections import Counter
import csv
import html
import json
from pathlib import Path
import time
import uuid

from common import IDENT, ROOT, HTTPProblem, Problem, atomic, chinese_output, digest, now, public_link, read, write
from records import Index, authors_line, landing, merge, plain, primary_doi, stable, year

INCLUDED = {"Core", "Relevant"}
PROVIDERS = {"openalex": {"doi", "search", "title", "semantic", "forward", "ids", "filter"},
             "s2": {"doi", "search", "citations", "references"}, "crossref": {"doi", "title"},
             "openlibrary": {"title", "isbn"}, "web": {"verified"}}


def settings(path=None):
    result = read(ROOT / "config.json")
    def overlay(base, patch):
        for k, v in patch.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                overlay(base[k], v)
            else:
                base[k] = v
    if path and path.exists():
        overlay(result, read(path))
    return result


def signature(q):
    fields = {k: q[k] for k in ("source", "op", "text", "filter", "sort", "limit", "page", "cursor") if k in q}
    return digest(json.dumps(fields, sort_keys=True).encode())[:16]


def validate_map(plan):
    if not isinstance(plan, dict) or not isinstance(plan.get("project"), str) or not plan["project"].strip():
        raise Problem("Research map requires a project name")
    topics = plan.get("topics", [])
    ids = [x.get("id", "") for x in topics]
    if not ids or len(ids) != len(set(ids)) or not all(IDENT.fullmatch(x) for x in ids):
        raise Problem("Research map requires unique topic IDs")
    for topic in topics:
        if not topic.get("name") or topic.get("parent") not in [None, *ids[:ids.index(topic["id"])]]:
            raise Problem("Provide each topic name and list its parent before it")
        if not 1 <= topic.get("priority", 3) <= 5:
            raise Problem("Topic priority ranges from 1 to 5")
        if not isinstance(topic.get("active", True), bool):
            raise Problem("Topic active must be true or false")
    siblings = {(topic.get("parent"), topic["name"].strip()) for topic in topics}
    if len(siblings) != len(topics):
        raise Problem("Topics under the same parent must have different names")
    if not any(topic.get("active", True) for topic in topics):
        raise Problem("Keep at least one active topic")


def queue_score(q, project):
    depth = q["level"]
    seen = Counter()
    for done in project.state["queries"].values():
        if done.get("attempts"):
            for topic in done["topics"]:
                seen[(topic, done["level"])] += 1
    topic_score = max(
        project.topics[t].get("priority", 3) + 1.2 * project.gap(t) - 7 * seen[(t, depth)]
        for t in q["topics"]
    )
    # An extensive seed list may yield to the first L1 pass. L2+ waits until
    # both seed and core frontiers have had their turn on available sources.
    seed_ahead = min(seen[(t, 0)] for t in q["topics"])
    stage = 1 if depth == 0 and seed_ahead >= 2 else depth
    return (-stage, topic_score + min(3, len(q["topics"]) - 1) + q.get("gain", 0), -depth)


class Project:
    def __init__(self, root, cfg):
        self.root = root
        self.path = root / "state.json"
        self.map_path = root / "research_map.json"
        self.cfg = cfg
        self.state = read(self.path, {})
        self.plan = read(self.map_path, {})
        self.topics = {t["id"]: t for t in self.plan.get("topics", [])}

    def init(self, plan_path, context_path, mode, max_new, *, workflow_revision=None):
        if self.state:
            raise Problem("Project already exists. Use status or enqueue to continue")
        plan = read(plan_path)
        validate_map(plan)
        defaults = self.cfg["modes"][mode]
        cap = defaults["max_new"] if max_new is None else max_new
        if cap < 0:
            raise Problem("max_new must be at least zero")
        self.plan = plan
        self.topics = {t["id"]: t for t in plan["topics"]}
        self.state = {"version": 1, "project": uuid.uuid4().hex, "mode": mode, "batch": 1, "max_new": cap,
                      "created": {}, "reused": {}, "intents": {}, "queries": {}, "rows": {},
                      "rounds": [], "budget": {}, "manual": {}, "failure": {}, "history": []}
        if workflow_revision:
            self.state["workflow_revision"] = workflow_revision
        if (self.root / "manual_downloads").is_symlink():
            raise Problem("manual_downloads must be a local directory")
        (self.root / "manual_downloads").mkdir(parents=True, exist_ok=True)
        if context_path:
            with atomic(self.root / "research_context.md") as new:
                new.write(context_path.read_text(encoding="utf-8"))
        self.enqueue(plan.get("queries", []))
        write(self.map_path, plan)
        self.save()

    def require(self):
        if self.state.get("version") != 1 or not self.topics:
            raise Problem("Initialize this project before running the command")

    def save(self):
        write(self.path, self.state)

    def event(self, kind, **fields):
        self.state["history"].append({"at": now(), "event": kind, "batch": self.state["batch"], **fields})
        self.save()

    def add_query(self, entry, *, completed=False):
        q = {k: v for k, v in entry.items() if k in {
            "source", "op", "text", "level", "topics", "filter", "sort", "page", "limit",
            "cursor", "gain", "strategy", "seed", "round", "gap_override"
        }}
        source, op = q.get("source"), q.get("op")
        if source not in PROVIDERS or op not in PROVIDERS[source]:
            raise Problem("Unknown source or operation in query plan")
        topics = q.get("topics", [])
        if not topics or any(t not in self.topics for t in topics):
            raise Problem("Every query needs known topic IDs")
        if self.state.get("workflow_revision") and any(not self.topics[t].get("active", True) for t in topics):
            raise Problem("Queue queries only for active topics in the approved plan")
        if q.get("level") not in range(5):
            raise Problem("Every query needs level 0–4")
        defaults = self.cfg["modes"][self.state["mode"]]
        q["limit"] = int(q.get("limit", defaults["page_size"]))
        q["page"] = int(q.get("page", 1))
        if not 1 <= q["limit"] <= 100 or q["page"] < 1:
            raise Problem("Query limit must be 1–100 and page must be positive")
        if not completed and source == "web":
            raise Problem("Web results must be recorded via ingest")
        if not -3 <= q.get("gain", 0) <= 3:
            raise Problem("Query gain must be in the range -3 to 3")
        q["topics"] = sorted(set(topics))
        key = signature(q)
        old = self.state["queries"].get(key)
        if old:
            if old["status"] == "paused_scope":
                old.update(status="queued", topics=sorted(set(topics)), retry_after=0, error=None)
            old["topics"] = sorted(set(old["topics"] + topics))
            for candidate in old.get("results", []):
                row = self.state["rows"].get(candidate)
                if row:
                    row["found_topics"] = sorted(set(row["found_topics"] + topics))
            return key
        self.state["queries"][key] = {**q, "status": "queued", "attempts": 0}
        return key

    def enqueue(self, entries):
        for entry in entries:
            self.add_query(entry)

    def gap(self, topic):
        roles = {r for row in self.state["rows"].values()
                 if not row.get("scope_hold") and topic in row.get("topics", [])
                 and row.get("screen", {}).get("tier") in INCLUDED
                 for r in row["screen"].get("roles", [])}
        needs = self.topics[topic].get("needs", ["theory", "empirical"])
        return len(set(needs) - roles)

    def saturated(self, field, name):
        cfg = self.cfg["stopping"]
        rounds = [r for r in self.state["rounds"] if r[field] == name and r["independent"] and r["complete"]
                  and r.get("workflow_revision") == self.state.get("workflow_revision")]
        n = cfg["rounds"]
        if n < 1 or len(rounds) < n:
            return False
        recent = rounds[-n:]
        if field == "topic":
            size = [r["screened"] for r in recent]
            return min(size) * 2 >= max(size) and all(r["new"] < cfg["topic_new_below"] for r in recent)
        return all(r["new"] / r["screened"] < cfg["source_yield_below"] for r in recent)

    def next(self, skip):
        max_level = self.cfg["modes"][self.state["mode"]]["max_level"]
        eligible = [
            (k, q) for k, q in self.state["queries"].items()
            if q["status"] in ("queued", "retry") and not (q.get("retry_after", 0) > time.time())
            and q["source"] not in skip and q["level"] <= max_level
            and (q["level"] <= 1 or q.get("gap_override") or (
                not self.saturated("source", q["source"])
                and any(not self.saturated("topic", t) for t in q["topics"])
            ))
        ]
        return max(eligible, key=lambda entry: queue_score(entry[1], self), default=None)

    def store_results(self, key, response, cache_hit=False):
        q = self.state["queries"][key]
        rows = self.state["rows"]
        idx = Index((i, row["record"]) for i, row in rows.items())
        raw, results, new, duplicates, suspect = response.get("records", []), [], [], 0, 0
        for candidate in raw:
            if not isinstance(candidate, dict) or not candidate.get("title"):
                continue
            candidate["title"] = plain(candidate["title"])
            if not candidate["title"]:
                continue
            same, unsure = idx.match(candidate)
            if len(same) == 1 and not unsure:
                identifier = same[0]
                merge(rows[identifier]["record"], candidate)
                duplicates += 1
            else:
                identifier = "c-" + uuid.uuid4().hex[:12]
                if same or unsure:
                    suspect += 1
                else:
                    new.append(identifier)
                rows[identifier] = {"record": candidate, "found_topics": [], "paths": [], "query_ids": [],
                                    "duplicate_review": sorted(set(same + unsure))}
            idx.add(identifier, rows[identifier]["record"])
            row = rows[identifier]
            row["found_topics"] = sorted(set(row["found_topics"] + q["topics"]))
            if key not in row["query_ids"]:
                row["query_ids"].append(key)
            label = f"{q['source']} / {q.get('strategy') or q['op']} / {key}"
            if label not in row["paths"]:
                row["paths"].append(label)
            if q.get("seed") and q["op"] == "doi" and primary_doi(candidate) == primary_doi({"DOI": q.get("text")}):
                row["seed"] = q["seed"]
            results.append(identifier)
        q.update({"status": "done", "completed_at": now(), "raw": len(raw), "results": list(dict.fromkeys(results)),
                  "new": new, "duplicates": duplicates, "suspect": suspect, "total": response.get("total"),
                  "next_cursor": response.get("next_cursor"), "cache": cache_hit})
        if not cache_hit and response.get("spend"):
            q["spend"] = response["spend"]
            self.state["budget"] = response["spend"]
        self.event("query", query=key, raw=len(raw), candidates=len(new), duplicates=duplicates, suspect=suspect)

    def run(self, sources, steps):
        skip = set()
        for _ in range(steps):
            choice = self.next(skip)
            if not choice:
                break
            key, q = choice
            q["attempts"] += 1
            self.save()
            provider_input = {k: q[k] for k in ("source", "op", "text", "filter", "sort",
                                                "limit", "page", "cursor") if k in q}
            try:
                response, hit = sources.search(provider_input)
                self.store_results(key, response, hit)
            except Problem as exc:
                status = getattr(exc, "status", None)
                terminal = status in (400, 404, 422)
                q["status"] = "error" if terminal else "retry"
                wait = getattr(exc, "retry", None)
                pause = max(60, int(wait)) if str(wait).isdigit() else 180 if status == 429 else 60
                q["retry_after"] = time.time() + pause
                q["error"] = str(exc)
                if q["source"] == "openalex" and sources._oa and sources._oa.info:
                    self.state["budget"] = sources._oa.info
                if not terminal:
                    skip.add(q["source"])
                self.event("query_failure", query=key, source=q["source"], reason=str(exc))
        return sorted(skip)

    def screen(self, decisions):
        valid = {"Core", "Relevant", "Peripheral", "Exclude", "Verify"}
        for decision in decisions:
            key, tier = decision.get("id"), decision.get("tier")
            row = self.state["rows"].get(key)
            if not row or tier not in valid:
                raise Problem("Invalid candidate ID or screening tier")
            dt = decision.get("topics", row["found_topics"])
            if any(t not in self.topics for t in dt):
                raise Problem("Invalid topic in screening decision")
            if tier in INCLUDED:
                if self.state.get("workflow_revision") and any(not self.topics[t].get("active", True) for t in dt):
                    raise Problem("Screen inclusions under active topics in the approved plan")
                if not dt or not decision.get("reason") or decision.get("basis") not in ("Title", "Abstract", "Full Text"):
                    raise Problem("Inclusion requires topics, reason and a valid screening basis")
                if row["duplicate_review"] and not decision.get("distinct_reason"):
                    raise Problem("Resolve the possible duplicate before inclusion")
            row["screen"] = {k: v for k, v in decision.items() if k not in ("id", "topics")}
            row["topics"] = list(dict.fromkeys(dt))
            row.pop("scope_hold", None)
            if decision.get("verified_seed"):
                row["seed"] = decision["verified_seed"]
            if decision.get("link_evidence") and (jstor := stable(decision.get("jstor"))):
                row["record"]["jstor"] = jstor
            if decision.get("link_evidence") and (url := public_link(decision.get("access_url"))):
                row["record"]["access_url"] = url
            row["screened_at"] = now()
            self.save()

    def round(self, topic, source, queries, independent):
        if topic not in self.topics or source not in PROVIDERS:
            raise Problem("Invalid topic or source for yield round")
        rows = self.state["rows"]
        runs = [self.state["queries"].get(k, {}) for k in queries]
        if not runs or any(q.get("status") != "done" or q["source"] != source or topic not in q["topics"] for q in runs):
            raise Problem("Yield rounds require successful complete queries for this topic and source")
        ids = {r for q in runs for r in q.get("results", [])}
        screened = {r for r in ids if rows[r].get("screen", {}).get("tier") in INCLUDED | {"Peripheral", "Exclude"}}
        new = {r for q in runs for r in q.get("new", [])
               if rows[r].get("screen", {}).get("tier") in INCLUDED and topic in rows[r].get("topics", [])}
        if not screened:
            raise Problem("No completed screening decisions in this round")
        if any(set(queries) & set(r["queries"]) and r["topic"] == topic for r in self.state["rounds"]):
            raise Problem("Do not reuse the same searches to claim an independent round")
        report = {"topic": topic, "source": source, "queries": queries, "screened": len(screened), "new": len(new),
                  "independent": bool(independent and not any(q.get("cache") for q in runs)),
                  "complete": screened == ids}
        if self.state.get("workflow_revision"):
            report["workflow_revision"] = self.state["workflow_revision"]
        self.state["rounds"].append(report)
        self.event("yield", **report)
        return report

    def selected(self):
        def priority(pair):
            _, row = pair
            topics = row.get("topics", [])
            return (row["screen"]["tier"] == "Core", bool(row.get("seed")), row["screen"].get("priority", 0),
                    max((self.topics[t].get("priority", 3) for t in topics), default=0), len(topics))
        rows = [(k, r) for k, r in self.state["rows"].items()
                if not r.get("scope_hold") and r.get("screen", {}).get("tier") in INCLUDED]
        return sorted(rows, key=priority, reverse=True)

    def shortlist(self, topic, status, limit):
        result = []
        for k, row in self.state["rows"].items():
            tier = row.get("screen", {}).get("tier", "Unscreened")
            if (topic and topic not in row["found_topics"]) or (status and tier.casefold() != status.casefold()):
                continue
            record = row["record"]
            fields = {"id": k, "tier": tier, "topics": row["found_topics"], "title": record["title"],
                      "authors": authors_line(record), "year": year(record), "venue": record.get("venue"),
                      "type": record.get("itemType"), "doi": primary_doi(record), "cites": record.get("citations"),
                      "abstract": record.get("abstractNote", "")[:1100], "duplicates": row["duplicate_review"],
                      "scope_hold": bool(row.get("scope_hold")),
                      "paths": row["paths"], "seed": row.get("seed"), "URL": landing(record)}
            result.append(fields)
            if len(result) >= limit:
                break
        return result

    def export(self):
        columns = ["id", "title", "authors", "year", "venue", "doi", "topics", "tier", "reason", "basis", "key", "pdf", "version", "source", "failure", "URL"]
        selected = {k: self.flat(k, row) for k, row in self.selected()}
        missing = [r for r in selected.values() if r["pdf"] not in ("Available", "Staged")]
        with atomic(self.root / "search_results.csv") as out:
            writer = csv.DictWriter(out, fieldnames=columns)
            writer.writeheader()
            writer.writerows(csv_safe(self.flat(k, row)) for k, row in self.state["rows"].items())
        with atomic(self.root / "unavailable.csv") as out:
            writer = csv.DictWriter(out, fieldnames=columns)
            writer.writeheader()
            writer.writerows(csv_safe(r) for r in missing)
        with atomic(self.root / "search_log.jsonl") as out:
            for stamp in self.state["history"]:
                out.write(json.dumps(stamp, ensure_ascii=False, default=str) + "\n")
        self.manual_html(missing)
        return self.summary()

    def flat(self, key, row):
        r, s = row["record"], row.get("screen", {})
        return {"id": key, "title": r["title"], "authors": authors_line(r), "year": year(r), "venue": r.get("venue") or r.get("publisher"),
                "doi": primary_doi(r), "topics": "；".join(self.topics[t]["name"] for t in row.get("topics", row["found_topics"])),
                "tier": s.get("tier", "Unscreened"), "reason": s.get("value") or s.get("reason"),
                "basis": s.get("basis"), "key": row.get("zotero_key"), "pdf": row.get("pdf_status", "Pending"),
                "version": row.get("pdf_version"), "source": row.get("pdf_source"),
                "failure": row.get("pdf_failure"), "URL": landing(r)}

    def manual_html(self, rows):
        def esc(value):
            return html.escape(str(value or ""), quote=True)
        context = self.root / "research_context.md"
        zh = chinese_output(self.cfg, context.read_text(encoding="utf-8") if context.exists() else "")
        lang, title, intro = (
            ("zh", "文献人工获取清单", "使用合法访问权限下载 PDF，放入 <code>manual_downloads/</code> 后交给 Skill 归档。专著节选请保留章节和版次。")
            if zh else ("en", "Manual acquisition queue", "Download permitted copies to <code>manual_downloads/</code>, then ask the skill to archive them. Keep chapter and edition information for excerpts."))
        catalog, unknown, pending_label, missing_doi, waiting, review_label = (
            ("出版社／目录入口", "访问入口待核实", "待归档", "未记录", "等待全文查找或归档", "待核实文件") if zh else
            ("Publisher or catalogue", "Access link unverified", "Awaiting archive", "Unrecorded",
             "Awaiting acquisition or archiving", "Files requiring review"))
        with atomic(self.root / "manual_acquisition.html") as out:
            out.write(f'<!doctype html><html lang="{lang}"><meta charset="utf-8"><title>{title}</title>'
                      '<style>body{font:16px system-ui;max-width:58rem;margin:2rem auto;padding:0 1rem;color:#202225}'
                      'article{border-top:1px solid #ddd;padding:1rem 0}h2{font-size:1.13rem}p{line-height:1.5}</style>'
                      f'<h1>{title}</h1><p>{intro}</p>')
            for row in rows:
                link = row["URL"]
                label = "JSTOR Stable URL" if stable(link) else catalog
                locator = f'<a href="{esc(link)}" rel="noreferrer">{label}</a>' if link else unknown
                zotero = (f'<a href="zotero://select/library/items/{esc(row["key"])}">{esc(row["key"])}</a>'
                          if row["key"] else pending_label)
                out.write(f'<article><h2>{esc(row["tier"])} · {esc(row["title"])}</h2>'
                          f'<p>{esc(row["authors"])} · {esc(row["year"])} · {esc(row["venue"])}</p>'
                          f'<p>{esc(row["topics"])}<br>{esc(row["reason"])}</p>'
                          f'<p>DOI {esc(row["doi"]) or missing_doi} · {locator} · Zotero {zotero}</p>'
                          f'<p>{esc(row["failure"]) or waiting}</p></article>')
            pending = [(p, d) for p, d in self.state["manual"].items()
                       if d["status"] not in ("archived", "archived_excerpt")]
            if pending:
                out.write(f"<h2>{review_label}</h2><ul>")
                for filename, entry in pending:
                    out.write(f'<li>{esc(filename)} · {esc(entry.get("reason"))}</li>')
                out.write("</ul>")
            out.write("</html>\n")

    def summary(self):
        rows, queries = self.state["rows"], self.state["queries"]
        selected = self.selected()
        tiers = Counter(r.get("screen", {}).get("tier", "Unscreened") for r in rows.values())
        platforms = {}
        for source in PROVIDERS:
            qs = [q for q in queries.values() if q["source"] == source]
            if not qs:
                continue
            high = [(k, r) for k, r in selected if any(queries.get(q, {}).get("source") == source for q in r["query_ids"])]
            platforms[source] = {"successful": sum(q["status"] == "done" for q in qs),
                                 "cache_hits": sum(bool(q.get("cache")) for q in qs),
                                 "raw": sum(q.get("raw", 0) for q in qs), "duplicates": sum(q.get("duplicates", 0) for q in qs),
                                 "exclusive_included": sum({queries[q]["source"] for q in r["query_ids"]} == {source} for _, r in high),
                                 "pdf_contribution": sum(r.get("pdf_source", "").casefold() == {"s2":"semantic scholar"}.get(source, source) and r.get("pdf_status") == "Available" for _, r in selected),
                                 "failed_or_paused": [q.get("error") for q in qs if q["status"] in ("retry", "error")]}
        return {"project": self.plan["project"], "mode": self.state["mode"], "batch": self.state["batch"],
                "candidate_count": len(rows), "raw_count": sum(q.get("raw", 0) for q in queries.values()),
                "tiers": tiers, "suspected_duplicates": sum(bool(r["duplicate_review"]) for r in rows.values()),
                "new_zotero_this_batch": sum(x["batch"] == self.state["batch"] for x in self.state["created"].values()),
                "reused": len(self.state["reused"]), "available": sum(r.get("pdf_status") == "Available" for _, r in selected),
                "missing": sum(r.get("pdf_status") == "Missing" for _, r in selected),
                "pending_pdf": sum(r.get("pdf_status") not in ("Missing", "Available") for _, r in selected),
                "coverage": {t: {"name": v["name"], "unfilled_functions": self.gap(t),
                                 "seeds": sorted({r["seed"] for _, r in selected if r.get("seed") and t in r.get("topics", [])}),
                                 "completed_levels": sorted({q["level"] for q in queries.values() if t in q["topics"] and q["status"] == "done"}),
                                 "assessment": v.get("coverage"), "next": v.get("next")}
                             for t, v in self.topics.items()},
                "query_queue": Counter(q["status"] for q in queries.values()),
                "platforms": platforms, "budget": self.state["budget"], "stop_reason": self.state.get("stop_reason")}


def csv_safe(row):
    return {k: ("'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v)
            for k, v in row.items()}
