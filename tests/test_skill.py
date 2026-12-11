"""Offline regression tests. No account credentials, public API calls or real Zotero writes."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from acquire import manual, ris
from common import HTTPProblem, Problem, write
from pdfs import conflicts_with_work, match
from project import Project, settings
from records import Index, creator
from sources import OpenAlex
from zotero import Zotero, is_pdf_excerpt


def item(title, d="", item_type="journalArticle", **extra):
    return {"title": title, "DOI": d, "itemType": item_type, "date": "2001",
            "creators": [creator(first="First", last="Author")], **extra}


class FakeOpenAlex:
    def __init__(self, used="0.9490", prepaid=0, price="0.001"):
        self.used = used
        self.prepaid = prepaid
        self.price = price
        self.calls = 0
        self.response_cost = "10"

    def __call__(self, url, **kwargs):
        if url.endswith("/rate-limit"):
            status = {"daily_budget_usd": 1, "daily_used_usd": self.used,
                      "daily_remaining_usd": str(Decimal(1) - Decimal(self.used)),
                      "prepaid_balance_usd": self.prepaid, "resets_at": "2030-01-02T00:00:00Z",
                      "per_second_limits": {"all_requests": 30},
                      "endpoint_costs_usd": {"search": self.price}}
            return json.dumps({"rate_limit": status}).encode(), {}
        self.calls += 1
        self.used = "0.95"
        return b'{"results":[]}', {"X-RateLimit-Credits-Used": self.response_cost,
                                   "X-RateLimit-Remaining": "500"}


class SkillTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)

    def budget(self, net):
        with patch("sources.credential", return_value="unit-test"):
            return OpenAlex(settings()["openalex"], net, self.tmp / "budget")

    def test_guard_serializes_two_projects_near_budget_limit(self):
        net = FakeOpenAlex()
        clients = [self.budget(net) for _ in range(3)]
        def search(client):
            try:
                return client.call("/works", {"search": "fixture"})
            except Problem as exc:
                return str(exc)
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(search, clients))
        self.assertEqual(net.calls, 1)
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1)
        self.assertTrue(any("safety stop" in str(r) for r in results))

    def test_guard_rejects_pricing_drift_and_prepaid(self):
        for net in (FakeOpenAlex(prepaid=.04), FakeOpenAlex(price="0.002"), FakeOpenAlex(price=None)):
            with self.assertRaises(Problem):
                self.budget(net).call("/works", {"search": "fixture"})
            self.assertEqual(net.calls, 0)

    def test_guard_persists_uncertain_request_on_restart(self):
        net = FakeOpenAlex(used="0.001")
        def broken(url, **kwargs):
            if url.endswith("/rate-limit"):
                return net(url, **kwargs)
            raise Problem("Connection expired after request submission")
        with self.assertRaises(Problem):
            self.budget(broken).call("/works", {"search": "fixture"})
        with self.assertRaisesRegex(Problem, "unsettled"):
            self.budget(net).call("/works", {"search": "fixture"})
        self.assertEqual(net.calls, 0)

    def test_guard_does_not_respend_when_preflight_lags(self):
        net = FakeOpenAlex()
        def lagged(url, **kwargs):
            if url.endswith("/rate-limit"):
                net.used = "0.9490"
            return net(url, **kwargs)
        self.budget(lagged).call("/works", {"search": "first"})
        with self.assertRaisesRegex(Problem, "safety stop"):
            self.budget(lagged).call("/works", {"search": "second"})
        self.assertEqual(net.calls, 1)

    def test_guard_releases_documented_free_http_error(self):
        net = FakeOpenAlex()
        def failed(url, **kwargs):
            if url.endswith("/rate-limit"):
                return net(url, **kwargs)
            raise HTTPProblem(503)
        with self.assertRaises(HTTPProblem):
            self.budget(failed).call("/works", {"search": "first"})
        self.budget(net).call("/works", {"search": "second"})
        self.assertEqual(net.calls, 1)

    def test_pdf_rejects_doi_mentioned_with_conflicting_title(self):
        desired = item("Public Political Behavior", "10.1234/fixture")
        info = {"needs_review": False, "pages": 9, "title": "Different Political Behavior",
                "author": "First Author", "subject": "", "front":
                    "Different Political Behavior\n First Author. Recent work DOI 10.1234/fixture is discussed."}
        self.assertFalse(match(info, desired))
        self.assertTrue(match(dict(info, title=desired["title"]), desired))
        self.assertFalse(match(dict(info, needs_review=True), desired))

    def test_no_doi_book_edition_and_preprint_identity(self):
        a = item("A Long Book Title", item_type="book", ISBN="0300048351")
        idx = Index([("book", a)])
        same = item("A Long Book Title", item_type="book", ISBN="9780300048353")
        other = item("A Long Book Title", item_type="book", ISBN="9780300102888")
        self.assertEqual(idx.match(same), (["book"], []))
        self.assertEqual(idx.match(other), ([], []))
        idx.add("paper", item("A Long Article Title", "10.1234/fixture"))
        self.assertEqual(idx.match(item("A Long Article Title", "10.1234/fixture", "preprint")), ([], []))
        idx.add("edition-2", item("Another Long Book Title", item_type="book", edition="Second edition"))
        self.assertEqual(idx.match(item("Another Long Book Title", item_type="book", edition="4")), ([], []))

    def test_ris_exports_chapter_parent_and_preserves_complex_pages(self):
        project = Project(self.tmp / "project", settings())
        plan = self.tmp / "plan.json"
        write(plan, {"project": "Collection", "topics": [{"id": "topic", "name": "Topic"}]})
        project.init(plan, None, "quick", None)
        chapter = item("A Chapter", item_type="bookSection", bookTitle="A Collected History",
                       venue="Publisher series", pages="31–43")
        article = item("An Article", venue="A Journal", pages="iv–vi, 51–54")
        for key, record in (("chapter", chapter), ("article", article)):
            project.state["rows"][key] = {"record": record, "screen": {"tier": "Core"}, "topics": ["topic"]}
        first, second = Path(ris(project)).read_text(encoding="utf-8").strip().split("\n\n")
        self.assertIn("TY  - CHAP\n", first)
        self.assertIn("T2  - A Collected History\n", first)
        self.assertNotIn("Publisher series", first)
        self.assertIn("SP  - 31\nEP  - 43\n", first)
        self.assertIn("JO  - A Journal\n", second)
        self.assertIn("SP  - iv–vi, 51–54\n", second)
        self.assertNotIn("EP  -", second)

    def test_pdf_book_match_checks_edition_and_chapter_scope(self):
        book = item("A Long Book Title", item_type="book", ISBN="9781568028996", edition="4")
        info = {"needs_review": False, "pages": 260, "title": book["title"], "author": "First Author",
                "subject": "", "front": "A Long Book Title\nFourth edition\nISBN-13: 978-1-56802-899-6"}
        self.assertTrue(match(info, book))
        self.assertFalse(match(dict(info, front="A Long Book Title\nSecond Edition\nISBN: 0-87187-635-3"), book))
        self.assertFalse(match(dict(info, front=info["front"].replace("Fourth edition", "Second edition")), book))
        self.assertFalse(match(dict(info, pages=30, front="Chapter Title: Introduction\nBook Title: A Long Book Title"), book))
        self.assertFalse(match(dict(info, pages=30), {**book, "numPages": 260}))

    def test_manual_full_work_contradictions_allow_ambiguous_scans(self):
        record = item("A Long Book Title", "10.1234/book", item_type="book")
        info = {"title": "Comparative Bureaucracies and Political Power",
                "front": "Comparative Bureaucracies and Political Power", "subject": "",
                "author": "Different Writer"}
        self.assertTrue(conflicts_with_work(info, record))
        self.assertTrue(conflicts_with_work(dict(info, title="", front="DOI: 10.1234/other"), record))
        self.assertFalse(conflicts_with_work(dict(info, title="", front="", subject=""), record))

    def test_manual_excerpt_coexists_with_full_pdf_and_safe_retry(self):
        project = Project(self.tmp / "project", settings())
        plan = self.tmp / "plan.json"
        write(plan, {"project": "Collection", "topics": [{"id":"topic","name":"Topic"}]})
        project.init(plan, None, "quick", None)
        record = item("A Long Book Title", item_type="book", ISBN="9781568028996", edition="4")
        row = {"record": record, "screen": {"tier": "Core"}, "topics": ["topic"]}
        project.state["rows"]["book"] = row
        tmp = self.tmp
        author = record["creators"][0]["lastName"]

        class FakeZotero(Zotero):
            server = "test-server"
            def __init__(self):
                self.book = {**record, "key": "BOOK0001", "collections": ["COLL0001"]}
                self.files = []
                self.tags = []

            def top(self):
                return [self.book]

            def collections(self):
                return [{"key": "COLL0001", "name": "Collection"}]

            def children(self, key):
                return self.files

            def item(self, key):
                return next((file for file in self.files if file["key"] == key), self.book)

            def create(self, resource, payload):
                key = f"ATT{len(self.files):05d}"
                self.files.append({**payload, "key": key})
                return key

            def write(self, route, method, data, extra=None, form=False):
                path = self.attach_path(route.split("/")[-2])
                path.write_bytes(self.pending.read_bytes())
                return {"exists": True}

            def attach_path(self, key):
                return tmp / key

            def pdf_tag(self, key, available):
                self.tags.append((key, available))

        z = FakeZotero()
        front = f"{record['title']} {author} Fourth edition ISBN-13: 978-1-56802-899-6"
        info = {"pages": 24, "title": record["title"], "author": author, "front": front, "subject": "",
                "needs_review": False}
        inbox = project.root / "manual_downloads"
        excerpt = inbox / "chapter.pdf"
        excerpt.write_bytes(b"chapter file")
        z.pending = excerpt
        with patch("acquire.Zotero", return_value=z), patch("acquire.ACCOUNT_LOCK", self.tmp / "lock"), \
                patch("acquire.inspect", return_value=info), patch("acquire.parse", return_value=front), \
                patch("zotero.inspect", return_value=info):
            args = {"filename": excerpt.name, "item": z.book["key"], "excerpt_title": "Ch. 3"}
            preview = manual(project, **args)
            self.assertEqual(preview[excerpt.name]["status"], "assigned")
            self.assertEqual(z.files, [])
            args["confirm"] = preview[excerpt.name]["confirmation"]
            result = manual(project, write_pdf=True, **args)
            self.assertEqual(result[excerpt.name]["status"], "archived_excerpt")
            self.assertTrue(is_pdf_excerpt(z.files[0]))
            self.assertIsNone(z.existing_pdf(z.files, 1000))
            self.assertEqual(row["pdf_status"], "Missing")
            self.assertEqual(z.tags, [])
            self.assertFalse(excerpt.exists())
            self.assertEqual(manual(project, write_pdf=True, **args), result)

            full = inbox / "full.pdf"
            full.write_bytes(b"complete file")
            z.pending = full
            full_args = {"filename":full.name,"item":z.book["key"]}
            preview = manual(project, **full_args)
            full.write_bytes(b"bytes changed after preview")
            result = manual(project, write_pdf=True, confirm=preview[full.name]["confirmation"], **full_args)
            self.assertEqual(result[full.name]["status"], "review")
            self.assertEqual(len(z.files), 1)
            self.assertTrue(full.exists())
            preview = manual(project, **full_args)
            result = manual(project, write_pdf=True, confirm=preview[full.name]["confirmation"], **full_args)
            self.assertEqual(result[full.name]["status"], "archived")
            self.assertEqual(len(z.files), 2)
            self.assertEqual(row["pdf_status"], "Available")
            self.assertFalse(full.exists())

    def test_multitopic_resume_precedes_depth(self):
        root = self.tmp / "task"
        plan = self.tmp / "map.json"
        topics = [{"id": k, "name": k, "priority": v} for k, v in [("a", 5), ("b", 3), ("c", 1)]]
        queries = [{"source": "openalex", "op": "search", "text": label, "topics": [topic], "level": level}
                   for label, topic, level in [("a1", "a", 1), ("a2", "a", 1), ("b1", "b", 1),
                                                ("c1", "c", 1), ("depth", "a", 2)]]
        write(plan, {"project": "test Zotero collection", "topics": topics, "queries": queries})
        project = Project(root, settings())
        project.init(plan, None, "deep", None)
        order = []
        class Fake:
            def search(self, q):
                order.append(q["text"])
                return {"records": []}, False
        project.run(Fake(), 1)
        reopened = Project(root, settings())
        reopened.run(Fake(), 4)
        self.assertEqual(order, ["a1", "b1", "c1", "a2", "depth"])


if __name__ == "__main__":
    unittest.main()
