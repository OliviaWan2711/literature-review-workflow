"""Local reading regressions; PDF source handling and Zotero traffic are isolated."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from common import Problem
from project import settings
from reading import FULL, SECTION, Reading
from read import cli, enqueue

REC = {"title": "A Political Example", "DOI": "10.1234/example", "date": "2026", "itemType": "journalArticle",
       "creators": [{"firstName": "A", "lastName": "Sample", "creatorType": "author"}]}
TEXT = "A Political Example by A Sample. This article assigns tests to two sets of events. " * 7


class ReadingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = self.root / "shared"
        self.project = self.root / "main"
        self.project.mkdir()
        self.context = self.project / "research_context.md"
        self.context.write_text("Version 1: Focus on political claims.")
        self.pdf = self.root / "source.pdf"
        self.pdf.write_bytes(b"fixture edition bytes")
        self.cfg = settings()
        self.r = Reading(self.project, self.library, self.cfg)
        patches = (
            patch("reading.inspect", return_value={"pages": 2}),
            patch("reading.visible_text", side_effect=lambda path, pages, layout=False: {p: TEXT for p in pages})
        )
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def job(self, mode="general", *, record=REC, zotero=None, reader=None, path=None):
        reader = reader or self.r
        key = reader.register(record, (mode,), "deep", pdf=path or self.pdf, zotero=zotero,
                              scope="complete", topics=["T2"])[0]["id"]
        return reader.job(key)

    def review(self, job, pages="1", *, reader=None):
        reader = reader or self.r
        reader.pages(job, pages, False)
        reader.checkpoint(job, {"section": "Study design", "pages": pages, "summary": "Actual review milestone."})

    def evidence(self, page=1):
        return {"ref": "design", "pdf_page": page, "section": "Model", "role": "method", "kind": "method",
                "source_quote": "assigns tests to two sets of events", "explanation_zh": "两组事件",
                "context": "Study design", "supports": "groups exist", "limits": "No causal claim",
                "project_target": "T2 case logic", "why_cite": "design", "use_at": "Research Design"}

    def test_wrong_source_and_unverified_evidence_cannot_publish(self):
        item = self.job(record={**REC, "title": "An Unrelated Model", "DOI": "10.1234/other"})
        self.review(item)
        with self.assertRaisesRegex(Problem, "identity not verified"):
            self.r.finalize(item, "# Results", [self.evidence()], SECTION)
        correct = self.job()
        self.review(correct)
        with self.assertRaisesRegex(Problem, "outside the reviewed scope"):
            self.r.evidence(correct, [self.evidence(page=2)])
        with self.assertRaisesRegex(Problem, "Anchor could not be verified"):
            self.r.evidence(correct, [{**self.evidence(), "source_quote": "a made-up quote"}])

    def test_matching_title_does_not_override_conflicting_edition_or_doi(self):
        book = {**REC, "itemType": "book", "edition": "2", "ISBN": "978-1-56802-899-6"}
        book.pop("DOI")
        with patch("reading.visible_text", return_value={1: "A Political Example\nA Sample\nFirst edition"}):
            with self.assertRaisesRegex(Problem, "edition or ISBN conflicts"):
                self.job(record=book)
        with patch("reading.visible_text", return_value={1: "A Political Example\nA Sample\nDOI: 10.1234/other"}):
            with self.assertRaisesRegex(Problem, "DOI conflicts"):
                self.job()

    def test_budget_error_keeps_resumable_job_and_checks_full_coverage(self):
        job = self.job()
        self.review(job)
        self.r.cfg["max_chars_per_extract"] = 1
        with self.assertRaisesRegex(Problem, "Text batch exceeds"):
            self.r.pages(job, "2", False)
        resumed = Reading(self.project, self.library, self.cfg)
        self.assertEqual(resumed.job(job["id"])["state"], "reading")
        self.assertEqual(resumed.reviewed(resumed.job(job["id"])), {1})
        with self.assertRaisesRegex(Problem, "every PDF page"):
            resumed.finalize(resumed.job(job["id"]), "# Note", [self.evidence()], FULL)

    def test_context_revision_and_cross_project_general_reuse(self):
        general = self.job()
        self.review(general, "1-2")
        saved = self.r.finalize(general, "- General\n  - Evidence {{design}}", [self.evidence()], FULL,
                                output_format="outline")
        self.assertEqual(saved["artifact"], self.r.finalize(general, "different", [], SECTION)["artifact"])
        with self.assertRaisesRegex(Problem, "bytes changed"):
            self.pdf.write_bytes(b"changed source")
            self.r.source(general)
        self.pdf.write_bytes(b"fixture edition bytes")
        other = Reading(self.root / "other", self.library, self.cfg)
        reused = self.job(reader=other)
        self.assertTrue(reused["reused"])
        self.assertEqual(reused["artifact"], saved["artifact"])
        project_a = self.job("research")
        self.r.adopt(project_a, general)
        project_saved = self.r.finalize(project_a, "# Scoped {{design}}", [self.evidence()], SECTION)
        self.context.write_text("Version 2: Look for a rival explanation.")
        project_b = self.job("research")
        self.assertNotEqual(project_a["id"], project_b["id"])
        self.assertEqual(project_a["artifact"], project_saved["artifact"])
        self.assertNotEqual(project_a["artifact"], general["artifact"])
        self.assertNotIn(project_a, self.r.current_jobs())

    def test_synthesis_resolves_checked_evidence_across_two_works(self):
        jobs = [self.job(), self.job(record={**REC, "title": "Another Political Example", "DOI": "10.1234/second"})]
        for job in jobs:
            # This synthetic corpus deliberately supplies both title lines for the eligibility mock.
            job["identity_verified"] = True
            self.review(job)
            self.r.finalize(job, "A method {{design}}", [self.evidence()], SECTION)
        entries = self.r.search(["两组"], ["T2"], "method")
        self.assertEqual(len(entries), 2)
        with self.assertRaisesRegex(Problem, "two distinct works"):
            self.r.synthesis("method", ["T2"], entries[0]["id"])
        body = "# Two methods\n\n" + " ".join(e["id"] for e in entries)
        for kind in ("claim", "theory", "method", "review"):
            out = self.r.synthesis(kind, ["T2"], body)
            self.assertEqual(out, self.r.synthesis(kind, ["T2"], body))
            self.assertIn("PDF p. 1", Path(out["path"]).read_text())

    def test_deep_outline_revises_legacy_brief_and_survives_repeat(self):
        job = self.job()
        self.review(job, "1-2")
        self.assertEqual(self.r.preferred_format(job, FULL), "outline")
        first = self.r.finalize(job, "# Brief {{design}}", [self.evidence()], FULL)
        with self.assertRaisesRegex(Problem, "--revise"):
            self.r.finalize(job, "- Claim\n  - Design", [self.evidence()], FULL, output_format="outline")
        with self.assertRaisesRegex(Problem, "indented sub-bullets"):
            self.r.finalize(job, "- Claim", [self.evidence()], FULL, revise=True, output_format="outline")
        outline = "- Claim\n  - Design {{design}}"
        later = self.r.finalize(job, outline, [self.evidence()], FULL, revise=True, output_format="outline")
        self.assertNotEqual(first["artifact"], later["artifact"])
        self.assertTrue(Path(first["artifact"], "note.md").is_file())
        self.assertEqual(later["output_format"], "outline")
        self.assertEqual(later, self.r.finalize(job, outline, [self.evidence()], FULL, output_format="outline"))

    def test_collection_cap_and_auto_depth_follow_project_priority(self):
        (self.project / "state.json").write_text(
            '{"rows":{"c1":{"zotero_key":"SAMPLE01","screen":{"tier":"Core"}}}}'
        )
        self.r.cfg.update(batch_deep=1, batch_focused=1)
        class FakeZotero:
            server = "fixture"
            def collections(self):
                return [{"name": "A collection", "key": "BOOKS123"}]
            def top(self, key):
                return [{**REC, "title": "Another item", "DOI": "10.1234/second", "key": "SAMPLE02"},
                        {**REC, "key": "SAMPLE01"},
                        {**REC, "title": "Third item", "DOI": "10.1234/third", "key": "SAMPLE03"}]
        args = cli().parse_args(["add", "--collection", "A collection", "--max-items", "2",
                                 "--depth", "auto", "--basis", "metadata"])
        with patch("read.Zotero", FakeZotero):
            result = enqueue(args, self.r)
        self.assertEqual(result["collection_size"], 3)
        self.assertEqual([j["depth"] for j in result["jobs"]], ["deep", "focused"])
        self.assertEqual(result["jobs"][0]["title"], REC["title"])

    def test_zotero_sync_creates_only_one_note_and_recovers_marker(self):
        job = self.job(zotero={"server": "local", "key": "SAMPLE01"})
        self.review(job)
        self.r.finalize(job, "# Note {{design}}", [self.evidence()], SECTION)
        notes = [{"itemType": "note", "key": "USERNOTE", "note": "user writing"}]
        class FakeZotero:
            server = "local"
            token = "fake"
            def item(self, key):
                return {**REC, "key": key}
            def children(self, key):
                return notes
            def create(self, resource, data):
                notes.append({**data, "key": "NEWNOTE1"})
                return "NEWNOTE1"
        with patch("reading.Zotero", FakeZotero), patch("reading.ACCOUNT_LOCK", self.root):
            self.assertEqual(self.r.sync(job), {"key": "NEWNOTE1", "created": True})
            self.assertEqual(self.r.sync(job), {"key": "NEWNOTE1", "created": False})
            self.assertEqual(notes[0]["note"], "user writing")
            self.assertIn("Citation Evidence", notes[-1]["note"])
            notes.pop()
            with self.assertRaisesRegex(Problem, "removed or edited"):
                self.r.sync(job)


if __name__ == "__main__":
    unittest.main()
