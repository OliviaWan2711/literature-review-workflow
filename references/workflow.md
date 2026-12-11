# Workflow and commands

Use Python 3.9+ on macOS or Linux and Poppler for PDF validation. This CLI has no Python package dependency. Agent Skills instructions, schema and workflow are portable. CLI file locking uses POSIX. Cite sources for research claims and keep the evidence trail in project state.

Run from the research workspace, using an absolute skill-script path. All command examples use `lit` to mean `python3 /path/to/skill/scripts/lit.py --project /path/to/project-state`. Pass any `--config` before the subcommand. The project's `config.json`, if present, overlays skill defaults recursively. State and cache are project-local. Do not put them in a public repository.

## Input and planning

Read Markdown/text directly; use local Word/PDF extraction where needed. Keep the original sources local. Generate `research_context.md` with research questions and explicit requirements, and the map with stable IDs and no secrets. Record topic role, gaps, why it matters, likely concepts and scholars, existing holdings, seeds, and overlaps. For subtopics put the immediate parent first. Supply a modest initial breadth-first query plan across all themes, including independent discovery paths. Empty seeds are fine. Extend the plan from results.

```json
{
  "project": "Presidential attention",
  "background": "Institutional conditions that shape public appeals",
  "topics": [
    {"id":"appeals","name":"Public appeals","priority":5,"role":"theory and empirical","priority_reason":"User priority","needs":["theory","empirical","counterevidence"],"seeds":["Exact title, known author and year"],"concepts":["going public"],"coverage":"Unscreened","next":"Verify seed"},
    {"id":"design","name":"Measurement design","parent":"appeals","priority":3,"needs":["methods"],"overlaps":["appeals"]}
  ],
  "queries": [
    {"source":"openalex","op":"title","text":"Exact title","topics":["appeals"],"level":0,"seed":"Exact title","strategy":"seed","limit":10},
    {"source":"openalex","op":"search","text":"\"going public\" AND presidents","topics":["appeals"],"level":1,"strategy":"direct"},
    {"source":"openalex","op":"search","text":"presidential appeals","sort":"cited_by_count:desc","topics":["appeals"],"level":1,"strategy":"influence"},
    {"source":"openalex","op":"search","text":"presidential appeals","filter":"publication_year:>2020","sort":"publication_date:desc","topics":["appeals"],"level":1,"strategy":"recency"}
  ]
}
```

- `lit init plan.json --context context.md --mode deep [--max-new N]`
- `lit inventory`, `lit budget`, `lit status`, `lit run --steps 8`.
- `lit candidates --topic appeals --limit 25`, `lit record c-ID`. `candidates --status Core` displays selected records.
- `lit enqueue queries.json` takes an array of query objects. It coalesces identical searches irrespective of assigned topics. `lit update-map updated.json` updates the evidence notes or adds topics while keeping collection identities stable.
- `lit ingest web.json` incorporates checked catalog, curated web or citation-trail results. Format `{"query":{"source":"web","op":"verified","text":"Distinct query or citation path","level":0,"topics":["appeals"],"strategy":"JSTOR catalogue"},"records":[{"title":"Exact title","date":"1994","itemType":"journalArticle","creators":[{"creatorType":"author","firstName":"A.","lastName":"Author"}],"DOI":"...","venue":"...","url":"https://..."}]}`. Include OA locations with `pdf`, `landing`, `source`, `version`, `oa:true` only when independently verified. `itemType` uses Zotero names. Supply source and edition evidence in the query or screening notes.
- Query options include `page`, OpenAlex `cursor`, `limit` (1–100), OpenAlex `filter`, `sort`, `gain` (-3 to 3) and `gap_override:true` for a documented high-value gap. Store pending citation frontiers as `ids` or `forward` queries and leave later experimental paths queued. Tiered scheduling scores priority, functions missing, new paths and cross-topic value, with a strong penalty for additional runs on an already-served topic at the same level.
- For backward snowballing pass the relevant seed's `references` as bounded batches of `W…|W…` in an OpenAlex `ids` task. For forward use `forward` with one W ID. `related` IDs are another low-cost route. For a large seed backlog first verify a few per topic, then give other themes their core pass. Revisit failed sources separately.

## Screening

A screening file is an array like the following. These scores are ordinal priorities inside a tier. Use the weights in config as judgment aids, and require substantive relevance. Verify retractions, conflicting metadata and older materials when consequential. Combine author/date/identifiers with actual title and version evidence when reviewing possible duplicates. Keep a conflicting record at `Verify` unless evidence shows a distinct edition or work. If two candidates describe the same manifestation, include the stronger record and exclude the duplicate with the reason. Never infer a JSTOR URL from a numeric DOI alone.

```json
[{
  "id":"c-ID", "tier":"Core", "topics":["appeals"], "priority":5, "basis":"Abstract",
  "reason":"直接比较分立政府下总统对反对党的措辞。",
  "value":"提供频率和语气的可复制基准，可与推文标注比较。",
  "roles":["theory","empirical"], "verified_seed":"Seed label if explicitly confirmed",
  "link_evidence":"JSTOR article metadata matched title and author",
  "jstor":"https://www.jstor.org/stable/1234",
  "external_oa_reviewed":true
}]
```

`lit screen decisions.json`. Use `distinct_reason` only after edition/identity review. Use `access_url` with `link_evidence` for a checked publisher or catalog link. Research functions include `theory`, `empirical`, `methods`, `review`, `counterevidence` and project-defined roles.

## Stops and resume

- Budget Stop. Only guarded OpenAlex calls. Unknown costs, paid/prepaid account, uncertain reconciliation and exhausted budget pause that source. Continue verified free discovery if valuable. After a run, use `budget` to read the authoritative remaining balance. Sum actual per-query costs only for uncached requests. Log which quota was consumed, UTC reset converted when useful, actual known cache-PDF charges, and distinguish verification from staging and archiving.
- Quantity Stop. `archive` reserves each new entry against batch cap before creation. Reuse, collection association and PDF additions remain available. `next-batch` explicitly starts the next batch and never resets the provider quota.
- Coverage Stop. Use topic roles, evidence and unresolved seed IDs. Report whether gaps merit effort. Set map `coverage` and `next`; identify what the current rounds actually covered rather than estimating percentage recall.
- Marginal Yield Stop. After fully screening each independent, successful expansion round, use `lit round TOPIC SOURCE QUERY_ID ... --independent`. Defaults are two similar topic rounds with fewer than three new Core/Relevant works each, or two independent source rounds below 5% new high-value yield. The script suppresses routine L2+ queries after the threshold. Overrides require a specific gap. Errors, partial screening, reused queries and cache hits do not establish saturation.
- `lit stop "reason"` then `lit report`. Check `search_results.csv`, `search_log.jsonl`, `unavailable.csv` and the manual HTML list. Recover missed work using stored queues and fresh Zotero/financial checks. If a hard interruption leaves an unresolved Zotero creation intent, locate its identity/import marker first. An operator may clear that single intent in the local state only after checking the library conclusively and making a state backup. Never clear an intent just to start a new batch.
- Live API writes and PDF checks can fail independently. A staged file counts only as locally validated. Archive retests local Zotero attachments after upload. Keep unresolved actions in the report.
