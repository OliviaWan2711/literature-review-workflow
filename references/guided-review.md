# Guided literature review

Use this workflow when the user asks to go from a topic or question to a literature review. Use the standalone search, acquisition, reading and synthesis commands for a single requested task. On an existing guided project, reopen the relevant stage when the user asks for more work. Use the user's working language for all substantive outputs and confirmations.

## 1. Plan from the user's idea

Start from a sentence, a proposal or a local file. Preserve stated constraints and ask only about a decision that materially changes the project. Propose a tractable question and a few major thematic blocks. Explain why each belongs, its scope, search terms in relevant languages, possible seed works, competing perspectives and where to search. Label unverified seeds as leads. A book, chapter or non-DOI work can be a stronger seed than a high-citation article. Use catalogues, bibliographies, field indexes, university presses or specialist sources when articles indexes underrepresent the field. For empirical work include data and methods. For historical, interpretive or theoretical work include primary/secondary sources, concepts, scope and scholarly disputes. Include the desired reading modes, depth, sample size or time cap where known, Zotero target and report scope. Usually show a compact plan with a proposed first pass and what would trigger expansion.

Create three local inputs using [Workflow and commands](workflow.md): a machine-readable map, research context Markdown and the user-facing plan report. The agent creates these from the brief. The user can approve the report in natural language. A plan draft needs no provider call or Zotero mutation. Use a separate project-state directory outside the skill itself.

Commands below use `guide` to mean `python3 /path/to/skill/scripts/workflow.py --project /path/to/project-state`. Run `guide status` at the start of every resumed session. Draft and report paths below are illustrative.

```sh
guide plan plan.json --context context.md --report plan-report.md --mode deep
guide status
guide approve TOKEN
```

After `plan`, show the actual snapshot path under `.workflow/` and pause. Run `approve` only after the user confirms that pending report. The agent reads the token from `status`; users can simply say “go ahead with this plan.” Approval starts the next phase in scope. A revised submission invalidates its previous token. A general request to complete the whole workflow does not skip the user's requested checkpoints.

## 2. Search, screen, archive and report

Execute the approved plan. Review available holdings, prioritize all themes in the initial pass and screen using the recorded inclusion and coverage criteria. Use only the guarded free providers and verify catalogue metadata when consequential. Schedule more work when it addresses a specific gap. Follow the [search commands](workflow.md), [source profiles](sources.md) and [Zotero acquisition instructions](acquisition.md). Request local write permission only if needed. Zotero remains the master library.

Give the user a short report with search paths, per-topic coverage, actual free quota data or unknowns, archived/new/reused works, verified full-text and excerpt counts, pending or blocked writes and missing primary material. Link `search_results.csv`, `unavailable.csv` and `manual_acquisition.html`. Separate real Zotero verification from any fallback staging or RIS export. Explain that institutionally obtained PDFs go in `manual_downloads/`. On “process my downloads”, preview matches, then apply confident assignments with the authorized Zotero workflow. Ambiguous files, distinct editions and chapters need evidence and an explicit parent or excerpt scope. Before asking the user to confirm this stage, include the suggested reading shortlist, modes and depths if reading is next. A stage report may include a labeled gap and a user-confirmed smaller corpus rather than waiting indefinitely for a blocked item.

```sh
guide submit acquisition acquisition-report.md
guide approve TOKEN
```

## 3. Read the actual sources

Use the chosen depth for each work. For a specified single work, use Deep when the user has no preference. For a batch or guided reading phase, present the proposed depth and priority for the works before starting. Use the existing stage handoff to confirm that plan, and ask a short question only when the choice materially changes the work. Offer Screening for triage, Focused for selected questions or sections, and Deep for a substantive nested-bullet map. Broad reading plans usually benefit from deeper treatment of a few central, contradictory or methodologically important sources. Use [Reading](reading.md) for general notes, project-specific notes, or both. Preserve the exact material reviewed, source versions and approved research context. A missing or unreadable full text gets a clear status. The brief can still use verified metadata or abstracts, but a full-text evidence record needs the real page, verified source language and an honest quote or paraphrase label. Use thesis-ready citations for important results, including printed and PDF pages when known, exact short quotes only when warranted, and substantive implications. Explain relevant omissions and identify unresolved evidence before submitting.

```sh
guide submit reading reading-report.md
guide approve TOKEN
```

## 4. Build and confirm a synthesis outline

Use [Citation evidence and synthesis](synthesis.md) to compare authors by claim, evidence, theoretical conflict, period or method. A literature review can map competing interpretations, evidentiary strength and boundary conditions, or situate a research question in a scholarly debate. Draft an outline with paragraph purposes, links to note IDs and competing evidence, reservation about unclear gaps, and the allowed scope. Recheck critical citations in the source. Save a `review` synthesis and submit its path with the short outline report. Where evidence is insufficient for cross-work inference, describe the gap and reopen reading or acquisition. Do not advance on a fabricated review.

```sh
reading synthesis-input review
reading synthesis-save review review-outline.md
guide submit review-outline outline-report.md --artifact /path/to/saved-review-outline.md
guide approve TOKEN
```

## 5. Deliver and confirm the literature review

Use the approved argumentative outline to draft the requested section in the user's style, scope and citation convention. Organize the review around claims, debates or periods. Describe how evidence converges or conflicts and where studies are genuinely comparable. Separate established claims, contested ones and the reviewer's interpretation. Check author/year, page, quotation and citation consistency and include references actually used. Preserve the project evidence IDs so subsequent edits are traceable. Deliver the draft and a brief status report that names outstanding source checks. If the user prefers an outline only, leave the workflow at that agreed scope and report it as outline completion.

```sh
reading synthesis-save review literature-review.md
guide submit review review-report.md --artifact /path/to/saved-review-draft.md
guide approve TOKEN
```

## Adjustments and recovery

- For a changed question or search scope, use `guide plan` with new context and a revised map. Keep old topic IDs, names and parents to preserve Zotero collections and history. Mark retired topics `"active": false`, add new IDs for replacements, and queue only active topics. After approval old pending queries pause. Carry over selected works by checking and re-screening them under the revised plan. Existing Zotero entries and historical notes remain usable. General notes can be reused after verifying relevance; project-specific notes from an old research context cannot silently supply project evidence for the revised one.
- For more sources or new downloads within the approved question, run `guide reopen acquisition --reason "user-requested supplement"`. A request to redo or expand notes can reopen `reading`; revise the synthesis at `review-outline` or `review`. Follow the normal checkpoint process again. `reopen` records the user’s request under the existing budget and archival limits.
- If work is interrupted, use `guide status`, `lit status` and `reading status --next N`. Reports and approved plans have immutable snapshots and approval tokens. Completed earlier versions remain in the project. Current reports should detail artifacts and real evidence, because a successful command cannot judge whether scholarly coverage is sufficient.
