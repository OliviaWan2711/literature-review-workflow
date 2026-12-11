# Citation evidence and literature synthesis

A citation record must locate a claim in the actual source and distinguish what the author says from what the reader infers. An abstract, a discovery note, a search result, and an existing model summary cannot stand in for page review. Validate English quotations against actual page text. Use brief paraphrases when layout, OCR or visual inspection prevents exact text matching. Do not combine fragments from different places as one quotation.

## Evidence records

Use `reading evidence-check JOB evidence.json` to validate locator and anchor. `finish` rechecks it, then publishes the Markdown and structured JSON together. In Markdown use `{{concept}}` to insert the generated ID for `ref: concept`. Store a handful of well-chosen primary records per paper. Each distinct passage is identified by work, source edition, PDF page and verified anchor or visual locator. The same ID can be shared across projects, with independent project interpretation. Use printed page only after checking the printed label. One-based PDF page is always required.

```json
[{
  "ref":"concept",
  "kind":"theory", "role":"qualification",
  "pdf_page":5, "printed_page":"103", "printed_verified":true,
  "section":"Model assumptions",
  "source_idea":"Faithful paraphrase tagged as such.",
  "anchor":"A short exact phrase from this page used solely for verification",
  "explanation_zh":"Explain the condition in the user’s working language.",
  "context":"The authors state the audience and actor assumptions before deriving predictions.",
  "project_target":"T2 / defensive rhetoric mechanism",
  "why_cite":"明确制度和听众机制的适用条件。",
  "use_at":"Theoretical framework",
  "supports":"A bounded statement the source warrants.",
  "limits":"This model does not measure social-media targeting."
}]
```

- Use `source_quote` for a short exact quotation **or** `source_idea` plus `anchor` for a paraphrase. Anchors are checked but omitted from published paraphrase records. For a truly visual item use `source_idea` plus a specific `visual_locator`, after recording a visual page check. Add `table_figure` for tables and figures. Write the explanation in the user’s language, separate from the original wording. The legacy JSON key is `explanation_zh` in every language. For secondary citations add `secondary_source` with the original attribution as reported by the paper, and verify the primary paper before treating it as direct evidence.
- Use `support`, `challenge`, `qualification` or `method` as the evidentiary role and `theory`, `claim`, `method` or `review` as the type. Project mode requires target, why cite, and likely location (introduction/puzzle, review, theory/hypotheses, design/measurement, discussion/limitations). Keep context, supports and limits concrete. Evidence search uses local literal terms, optionally filtered by topic and type. Query known synonyms separately, then compare results. There is no semantic index or remote model service.

## Synthesis workflow

`reading synthesis-input theory --topic T2` returns completed notes and available evidence IDs for that scope. Read the notes. Return to the original page for especially important citations, disagreements and numerical findings. Then draft Markdown with the actual IDs and apply `reading synthesis-save theory result.md --topic T2` (the same scope as the input). Save only when IDs from at least two distinct works support the cross-work result. Report evidence scarcity when that condition is unmet. An ID's presence enables traceability; it does not independently validate the scholarly inference.

| Kind | Output |
|---|---|
| `theory` | Theory and Debate Map organized by theoretical problems. Show origins, propositions, mechanisms, competing explanations, conditions, theoretical extensions, contradictory results and whether they are truly comparable. |
| `claim` | Claim–Evidence Matrix. One row per plausible claim with support, challenge, qualifications, evidence IDs, design strength and the narrow conclusion the evidence permits. Keep empty or contested cells visible. |
| `method` | Method Bank. Compare use cases, cited studies, data and units, variables, model/estimand, identifying assumptions, validation, costs, fit, limitations and simpler alternatives. Use method-kind evidence. |
| `review` | Literature Review Support. Follow the requested outline, with each paragraph's argumentative goal, theoretical progression, candidate citations with Evidence IDs and unresolved gaps. For a standalone support request, deliver the outline. In a guided review follow the approved outline with the requested full evidence-linked draft. |

Project notes and syntheses belong under the project's `reading/` directory. The appendix added by `synthesis-save` provides the source page and note link for every cited ID. Rerunning identical inputs returns the same artifact. Use scoped material, qualify explanatory strength by design and coverage, and keep provisional claims explicit.
