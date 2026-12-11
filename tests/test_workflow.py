"""Regression tests for guided approvals, scope changes and the review handoff."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import Problem, write
from project import Project, settings
from reading import FULL, Reading
from workflow_state import Workflow

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
TOPIC = {"id": "print", "name": "Print circulation", "needs": ["theory"]}
QUERY = {"source": "openlibrary", "op": "title", "text": "Print culture", "level": 1, "topics": ["print"]}


class GuidedWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.context = self.root / "context.md"
        self.context.write_text("How did print circulation change participation?")
        self.report = self.root / "report.md"
        self.report.write_text("Bounded humanities corpus with a catalogue route.")
        self.map = self.root / "map.json"
        write(self.map, {"project": "Print culture", "topics": [TOPIC], "queries": [QUERY]})
        self.cfg = settings()

    def cli(self, script, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / f"{script}.py"), "--project", str(self.project), *args],
                              capture_output=True, text=True, timeout=8, check=False)

    def guide(self):
        return Workflow(self.project, self.cfg)

    def approve_initial(self):
        proposal = self.guide().propose(self.map, self.context, self.report, max_new=3)
        self.guide().approve(proposal["token"])

    def advance(self, stage, artifact=None):
        report = self.guide().submit(stage, self.report, artifact)
        return self.guide().approve(report["token"])

    def test_plan_approval_blocks_discovery_and_rejects_stale_report(self):
        original = self.guide().propose(self.map, self.context, self.report)
        self.assertFalse((self.project / "state.json").exists())
        self.assertIn("awaiting user approval", self.cli("lit", "run", "--steps", "1").stderr)
        self.assertIn("awaiting user approval", self.cli("read", "add", "--candidate", "c-missing").stderr)
        self.assertIn("awaiting user approval", self.cli("read", "pages", "r-any", "1").stderr)
        self.assertIn("awaiting user approval", self.cli("read", "render", "r-any", "1", "case.png").stderr)
        revised = self.guide().propose(self.map, self.context, self.report, max_new=3)
        with self.assertRaisesRegex(Problem, "stale"):
            self.guide().approve(original["token"])
        after = self.guide().approve(revised["token"])
        self.assertEqual(after["stage"], "acquisition")
        self.assertEqual(json.loads((self.project / "state.json").read_text())["max_new"], 3)
        (self.project / "research_context.md").write_text("Unapproved new context")
        self.assertIn("scope or context was edited", self.cli("lit", "run").stderr)

    def test_new_scope_pauses_queries_and_clears_only_after_rescreen(self):
        self.approve_initial()
        project = Project(self.project, self.cfg)
        done = next(iter(project.state["queries"]))
        project.store_results(done, {"records": [{"title": "Printing in a different period", "itemType": "book"}]})
        old = project.state["queries"][done]["results"][0]
        decision = {"id": old, "tier": "Core", "topics": ["print"], "basis": "Full Text", "reason": "Original scope"}
        project.screen([decision])
        project.enqueue([{**QUERY, "text": "Earlier printers"}])
        project.save()
        self.assertEqual(len(project.selected()), 1)

        replacement = {"id": "trade", "name": "Book trade", "priority": 5}
        revised_query = {**QUERY, "text": "Booksellers and trade", "topics": ["trade"]}
        write(self.map, {"project": "Print culture", "topics": [{**TOPIC, "active": False}, replacement],
                         "queries": [revised_query]})
        self.context.write_text("Revised scope: commercial booksellers.")
        proposal = self.guide().propose(self.map, self.context, self.report)
        self.assertIn("awaiting user approval", self.cli("lit", "archive").stderr)
        self.guide().approve(proposal["token"])
        after = Project(self.project, self.cfg)
        self.assertEqual(after.next(set())[1]["text"], revised_query["text"])
        self.assertEqual(after.state["queries"][done]["status"], "done")
        self.assertIn("paused_scope", {q["status"] for q in after.state["queries"].values()})
        self.assertIn(old, after.state["rows"])
        self.assertEqual(after.selected(), [])
        after.screen([{**decision, "topics": ["trade"], "reason": "Independently useful as a comparison"}])
        self.assertEqual(after.selected()[0][0], old)

    def test_review_uses_scoped_evidence_and_reopens_for_supplements(self):
        self.approve_initial()
        pending = self.guide().submit("acquisition", self.report)
        self.assertIn("awaiting user approval", self.cli("lit", "manual", "--apply").stderr)
        self.guide().approve(pending["token"])
        reader = Reading(self.project, self.root / "general", self.cfg)
        ids = []
        for number in (1, 2):
            title = f"Case Study {number} on Print Culture"
            passage = f"{title} by Alex Rivera. Pamphlets reached distinct readers in a library." * 4
            source = self.root / f"study-{number}.pdf"
            source.write_bytes(f"synthetic PDF bytes {number}".encode())
            record = {"title": title, "date": "2025", "itemType": "book",
                      "creators": [{"firstName": "Alex", "lastName": "Rivera", "creatorType": "author"}]}
            evidence = {"ref": "finding", "section": "Evidence", "pdf_page": 1, "printed_page": "2",
                        "printed_verified": True, "kind": "claim", "role": "support",
                        "source_quote": "Pamphlets reached distinct readers", "explanation_zh": "Recorded readers.",
                        "context": "A local study", "supports": "Identifies readers", "limits": "One library",
                        "project_target": "Circulation", "why_cite": "Compare audiences", "use_at": "Body"}
            with patch("reading.inspect", return_value={"pages": 1}), patch("reading.visible_text", return_value={1: passage}):
                refs = reader.register(record, ("general", "research"), "deep", pdf=source,
                                       scope="complete", topics=["print"])
                for ref in refs:
                    job = reader.job(ref["id"])
                    reader.pages(job, "1", False)
                    reader.checkpoint(job, {"section": "Evidence", "pages": "1", "summary": "Reviewed the case evidence."})
                    note = reader.finalize(job, "- Claim\n  - Source {{finding}}", [evidence], FULL, output_format="outline")
                ids.append(json.loads((Path(note["artifact"]) / "evidence.json").read_text())[0]["id"])
        self.advance("reading")
        self.assertEqual(len(reader.search([], ["print"], atlas=True)["notes"]), 4)
        outline=reader.synthesis("review", ["print"], "# Outline\n" + " ".join(ids))
        self.advance("review-outline", Path(outline["path"]))
        with self.assertRaisesRegex(Problem, "after the outline"):
            self.guide().submit("review", self.report, Path(outline["path"]))
        review = reader.synthesis("review", ["print"], "# Draft: readers differed across these cases\n" + " ".join(ids))
        self.assertEqual(self.advance("review", Path(review["path"]))["stage"], "complete")
        self.assertEqual(self.guide().reopen("acquisition", "Add the reviewer's requested chapter")["stage"], "acquisition")
        self.assertTrue(Path(review["path"]).is_file())
        self.context.write_text("Different research question")
        revised = self.guide().propose(self.map,self.context,self.report)
        self.guide().approve(revised["token"])
        after = Reading(self.project, self.root / "general", self.cfg)
        self.assertEqual({note["mode"] for note in after.search([], [], atlas=True)["notes"]}, {"general"})


if __name__ == "__main__":
    unittest.main()
