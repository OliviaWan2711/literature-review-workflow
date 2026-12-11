"""Opt-in approval checkpoints for a guided literature review."""
import uuid
import json

from common import Problem, atomic, digest, now, read, write
from project import Project, validate_map

STAGES = ("plan", "acquisition", "reading", "review-outline", "review")
GUIDE = "workflow.json"


def plan_scope(plan):
    return {**plan, "topics": [{k: v for k, v in topic.items() if k not in ("coverage", "next")}
                               for topic in plan["topics"]]}


def map_digest(plan):
    return digest(json.dumps(plan_scope(plan), sort_keys=True, ensure_ascii=False).encode())


def require_stage(root, allowed):
    state = read(root / GUIDE)
    if not state:
        return
    stage = state["stage"]
    if stage not in allowed or state.get("pending"):
        detail = " has a report awaiting user approval" if state.get("pending") else ""
        raise Problem(f"Guided workflow is at {stage}{detail}. Use workflow.py status.")
    verify_scope(root, state)


def verify_scope(root, state):
    if state.get("scope_hash") and (
        state["scope_hash"] != map_digest(read(root / "research_map.json"))
        or state["context_hash"] != digest((root / "research_context.md").read_bytes())
    ):
        raise Problem("The approved scope or context was edited. Use workflow.py plan to propose the change.")


class Workflow:
    def __init__(self, root, cfg):
        self.root = root
        self.cfg = cfg
        self.file = root / GUIDE
        self.state = read(self.file, {"schema": 1, "stage": "plan", "revision": None, "history": []})
        if self.state.get("schema") != 1:
            raise Problem("Unsupported workflow state version")

    def summary(self):
        return self.state

    def record(self, action, **entry):
        self.state["history"].append({"at": now(), "action": action, "revision": self.state["revision"], **entry})
        write(self.file, self.state)

    def pending(self, stage, report, **fields):
        raw = report.read_bytes()
        if not raw.strip():
            raise Problem("The stage report is empty")
        token = uuid.uuid4().hex[:12]
        rel = f".workflow/{token}/report.md"
        with atomic(self.root / rel, binary=True) as out:
            out.write(raw)
        return {"stage": stage, "token": token, "report": rel, "sha256": digest(raw), **fields}

    def propose(self, map_path, context, report, mode=None, max_new=None):
        project = Project(self.root, self.cfg)
        plan = read(map_path)
        validate_map(plan)
        raw = context.read_bytes()
        if not raw.strip() or len(raw) > 512 * 1024:
            raise Problem("Research context is empty or exceeds 512 KiB")
        if project.state:
            self.validate_revision(project, plan)
        mode = mode or project.state.get("mode") or self.cfg["mode"]
        cap = max_new if max_new is not None else project.state.get("max_new", self.cfg["modes"][mode]["max_new"])
        if cap < 0:
            raise Problem("max-new must be nonnegative")
        # Validate queries without touching network, Zotero or a live queue.
        probe = Project(self.root, self.cfg)
        probe.state = {"mode": mode, "queries": {}, "rows": {}, "workflow_revision": "proposal"}
        probe.topics = {item["id"]: item for item in plan["topics"]}
        probe.enqueue(plan.get("queries", []))
        previous = self.state.get("pending")
        approval = self.pending("plan", report, mode=mode, max_new=cap)
        folder = (self.root / approval["report"]).parent
        write(folder / "map.json", plan)
        with atomic(folder / "context.md", binary=True) as out:
            out.write(raw)
        approval.update(map_hash=digest((folder / "map.json").read_bytes()), context_hash=digest(raw))
        self.state.update(stage="plan", pending=approval)
        self.record("proposed", stage="plan", token=approval["token"],
                    supersedes=previous["token"] if previous else None)
        return approval

    def submit(self, stage, report, artifact=None):
        if stage == "plan" or stage != self.state["stage"]:
            raise Problem("Submit a report for the current stage. Use plan to propose a research plan.")
        verify_scope(self.root, self.state)
        previous = self.state.get("pending")
        approval = self.pending(stage, report)
        if stage in ("review-outline", "review"):
            if not artifact:
                raise Problem("Attach the saved review synthesis with --artifact")
            self.snapshot_review(stage, artifact, approval)
        elif artifact:
            raise Problem("Use --artifact only for a saved review outline or draft")
        self.state["pending"] = approval
        self.record("submitted", stage=stage, token=approval["token"],
                    supersedes=previous["token"] if previous else None)
        return approval

    def snapshot_review(self, stage, artifact, approval):
        from reading import DEFAULT_LIBRARY, EVIDENCE_ID, Reading

        artifact = artifact.resolve()
        if artifact.parent != (self.root / "reading" / "synthesis").resolve() or not artifact.name.startswith("review-"):
            raise Problem("Use a review artifact published by read.py synthesis-save review")
        raw = artifact.read_bytes()
        ids = set(EVIDENCE_ID.findall(raw.decode("utf-8")))
        current = Reading(self.root, DEFAULT_LIBRARY, self.cfg).search([], [])
        works = {row["id"]: row["work"] for row in current}
        if not ids <= works.keys() or len({works[key] for key in ids}) < 2:
            raise Problem("The review needs current-scope evidence from at least two distinct works")
        checksum = digest(raw)
        if stage == "review" and any(entry.get("revision") == self.state["revision"]
                                     and entry["action"] == "approved" and entry["stage"] == "review-outline"
                                     and entry.get("artifact_sha256") == checksum for entry in self.state["history"]):
            raise Problem("Submit the review draft after the outline has been approved")
        rel = f".workflow/{approval['token']}/{stage}.md"
        with atomic(self.root / rel, binary=True) as out:
            out.write(raw)
        approval.update(artifact=rel, artifact_sha256=checksum)

    def validate_revision(self, project, plan):
        if project.state.get("intents"):
            raise Problem("Reconcile interrupted Zotero writes before revising this project")
        old = {item["id"]: (item["name"], item.get("parent")) for item in project.plan["topics"]}
        new = {item["id"]: (item["name"], item.get("parent")) for item in plan["topics"]}
        if plan["project"] != project.plan["project"] or any(new.get(key) != value for key, value in old.items()):
            raise Problem("Preserve the project name and old topic identities. Retire a topic with active:false; add a new ID for a replacement.")

    def activate(self, approval):
        folder = (self.root / approval["report"]).parent
        map_path, context = folder / "map.json", folder / "context.md"
        if digest(map_path.read_bytes()) != approval["map_hash"] or digest(context.read_bytes()) != approval["context_hash"]:
            raise Problem("The proposed plan or context changed. Propose and approve a new snapshot.")
        project = Project(self.root, self.cfg)
        token = approval["token"]
        if project.state.get("workflow_revision") == token:
            return
        if not project.state:
            project.init(map_path, context, approval["mode"], approval["max_new"], workflow_revision=token)
            return
        plan = read(map_path)
        self.validate_revision(project, plan)
        project.plan = plan
        project.topics = {item["id"]: item for item in plan["topics"]}
        project.state.update(mode=approval["mode"], max_new=approval["max_new"], workflow_revision=token, stop_reason=None)
        for query in project.state["queries"].values():
            if query["status"] in ("queued", "retry"):
                query["status"] = "paused_scope"
        for row in project.state["rows"].values():
            row["scope_hold"] = True
        project.enqueue(plan.get("queries", []))
        write(project.map_path, plan)
        with atomic(self.root / "research_context.md", binary=True) as out:
            out.write(context.read_bytes())
        project.event("workflow_scope", revision=token)

    def approve(self, token):
        pending = self.state.get("pending")
        if not pending or token != pending["token"]:
            raise Problem("This approval token is stale or unknown. Ask the user about the current report.")
        report = self.root / pending["report"]
        if digest(report.read_bytes()) != pending["sha256"]:
            raise Problem("The report changed. Submit and approve a new snapshot.")
        if pending.get("artifact") and digest((self.root / pending["artifact"]).read_bytes()) != pending["artifact_sha256"]:
            raise Problem("The review artifact changed. Submit and approve a new snapshot.")
        stage = pending["stage"]
        if stage == "plan":
            self.activate(pending)
            self.state["revision"] = token
            self.state["scope_hash"] = map_digest(read(self.root / "research_map.json"))
            self.state["context_hash"] = pending["context_hash"]
        else:
            verify_scope(self.root, self.state)
        index = STAGES.index(stage) + 1
        self.state.update(pending=None, stage=STAGES[index] if index < len(STAGES) else "complete")
        self.record("approved", **pending)
        return self.summary()

    def reopen(self, stage, reason):
        current = self.state["stage"]
        if not self.state["revision"] or current == "plan":
            raise Problem("Approve the current research plan before reopening a stage")
        if not reason.strip():
            raise Problem("Record the user's requested change")
        if stage not in STAGES[1:] or (current in STAGES and STAGES.index(stage) > STAGES.index(current)):
            raise Problem("You can reopen the current or a previous stage")
        previous = self.state.get("pending")
        self.state.update(stage=stage, pending=None)
        self.record("reopened", stage=stage, reason=reason, supersedes=previous["token"] if previous else None)
        return self.summary()
