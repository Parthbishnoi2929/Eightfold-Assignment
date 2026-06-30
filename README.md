# Candidate Profile Transformation Pipeline — Step 2 Implementation

This is the working-code implementation of the Step 1 Technical Design
(`ParthBishnoi_parthbishnoi290_gmail_com_Eightfold.pdf`), built for the
Eightfold AI internship assessment. It implements the exact pipeline,
canonical schema, merge policy, and runtime projection system described
in that design document.

## 1. Setup

```bash
# 1. Create and activate a virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt
```

Requires Python 3.9+ (uses only `argparse`, `json`, `re`, `datetime`, `uuid`
from the standard library, plus `jsonschema` for validation).

## 2. Run

**Default canonical-shaped projection**, using all three sample sources
(one structured + two unstructured):

```bash
python main.py \
  --ats sample_inputs/ats_source.json \
  --resume sample_inputs/resume_source.txt \
  --recruiter-notes sample_inputs/recruiter_notes.txt \
  --config configs/default_config.json \
  --out outputs/output_default.json \
  --canonical-out outputs/canonical_record.json
```

**Custom projection** (`search_card` — a renamed, trimmed, recruiter-facing
view defined entirely by a runtime JSON config, no code changes):

```bash
python main.py \
  --ats sample_inputs/ats_source.json \
  --resume sample_inputs/resume_source.txt \
  --recruiter-notes sample_inputs/recruiter_notes.txt \
  --config configs/search_card_config.json \
  --out outputs/output_search_card.json
```

`--canonical-out` is optional and dumps the raw pre-projection canonical
record (useful for debugging merge/conflict behavior).

Run with any subset of sources — `--ats`, `--resume`, `--recruiter-notes`
are all independently optional (at least one is required). Missing or
corrupted files degrade gracefully rather than crashing (see §7).

## 3. Run tests

```bash
python -m pytest tests/ -v
```

31 tests covering normalization edge cases, merge/conflict resolution,
missing/corrupted-source handling, and the projection engine.

## 4. Project structure

```
.
├── main.py                       # CLI entry point: orchestration, validation, I/O
├── pipeline.py                   # Core pipeline: adapters, merge, conflict resolution, projection
├── utils.py                      # Stateless helpers: normalization, schema validation, file I/O
├── adapters_real_world.py        # [Optional] Real-world adapters: PDF/DOCX/CSV/LinkedIn/GitHub
├── requirements.txt
├── requirements-extended.txt     # [Optional] deps for adapters_real_world.py
├── README.md
├── sample_inputs/
│   ├── ats_source.json           # Structured source (ATS export)
│   ├── resume_source.txt         # Unstructured source (plain-text resume)
│   ├── recruiter_notes.txt       # Unstructured source (free-text recruiter notes)
│   └── corrupted_source.json     # Deliberately malformed JSON, for edge-case testing
├── sample_inputs_extended/       # [Optional] sample inputs for the real-world adapters
│   ├── resume_source.pdf
│   ├── resume_source.docx
│   └── ats_export.csv
├── configs/
│   ├── default_config.json       # Pass-through projection (full canonical schema)
│   ├── search_card_config.json   # Custom projection: renamed, trimmed, normalized
│   └── skill_dictionary.json     # Canonical skill-name lookup table
├── schemas/
│   └── canonical_schema.json     # JSON Schema for the internal canonical record
├── outputs/
│   ├── canonical_record.json     # Pre-projection canonical record (sample run output)
│   ├── output_default.json       # Default-projection sample output
│   ├── output_search_card.json   # Custom-projection sample output
│   ├── canonical_record_real_world.json  # [Optional] extended-source sample output
│   └── output_real_world.json            # [Optional] extended-source sample output
└── tests/
    ├── test_pipeline.py
    └── test_adapters_real_world.py  # [Optional] skips if extended deps aren't installed
```

Three source files as required for the assessment deliverable: `main.py`
(orchestration/CLI), `pipeline.py` (the pipeline itself: adapters → merge →
projection), `utils.py` (pure normalization/validation helpers). This mirrors
the 12-stage diagram in the Step 1 design — `main.py` is the conductor,
`pipeline.py` is every stage of the pipeline, `utils.py` is the toolbox
every stage reaches into. `adapters_real_world.py` (§10) is an explicitly
optional, separately-documented fourth file for production-shaped sources
beyond the assessment's scope — it doesn't change or replace anything in
the core three.

## 5. Pipeline stages (maps directly to Step 1 §1)

| Step 1 stage | Where it lives |
|---|---|
| 1. Detect sources | `main.py` builds `source_paths` from CLI flags |
| 2. Parse (adapter) | `pipeline.adapt_ats_json` / `adapt_resume_text` / `adapt_recruiter_notes` |
| 3. Extract fields | Same adapters — each returns a list of `FieldObservation` |
| 4. Canonical mapping | Adapters write directly into canonical field names (e.g. `employer` → `experience[].company`) |
| 5. Normalize | `utils.normalize_phone_e164`, `normalize_date`, `normalize_skill_name`, `normalize_email`, `normalize_country` |
| 6. Merge (per field, by match key) | `pipeline.merge_observations` |
| 7. Conflict resolution | Same function — trust-score-based scalar resolution, union for lists |
| 8. Confidence assignment | `pipeline.compute_confidence`, `compute_overall_confidence` |
| 9. Provenance tagging | Every `merge_observations` branch appends a provenance record |
| 10. Projection (runtime config) | `pipeline.project_record` |
| 11. Schema validation | `pipeline.build_projection_schema` + `utils.validate_against_schema` |
| 12. Final JSON output | `main.py` writes the validated, projected JSON |

Match key (Step 1 §3) is implicit rather than a separate dedup pass: since
this assessment processes **one candidate per run** (all sources describe
the same person), every observation from every source is merged into a
single record by canonical field name. In a multi-candidate batch, the
match key (`normalized email ∪ normalized phone ∪ fuzzy name+company`)
would group raw source records into per-candidate bundles *before* this
pipeline runs — see "Descoped" below.

## 6. Design decisions worth knowing for review

- **`FieldObservation` is a thin data holder, not a behavior class.**
  Adapters construct it directly; the merger reasons about lists of it.
  This keeps merge/conflict logic source-agnostic — it never needs to know
  whether a value came from JSON or regex-parsed text, only its trust
  score and method quality.
- **Confidence formula** follows Step 1 exactly:
  `confidence = source_trust × extraction_method_quality × (1 + agreement_bonus)`,
  capped at 1.0. `extraction_method_quality` is 1.0 for direct structured
  field reads and 0.75 for regex-based extraction from free text — this
  reflects that the *same* fact pulled from unstructured text is
  inherently less reliable than reading it from a typed JSON field, even
  from an equally trusted source.
- **Scalar conflict resolution** picks the highest-trust source as the
  winner; losers are recorded in `provenance` with `"note": "alternate"`
  at half their computed confidence, so nothing is silently dropped and a
  reviewer can always see what was overridden and why.
- **List-field merge never sums confidence.** Per Step 1 §3
  ("confidences merged, not summed"), when 2+ sources agree on a skill,
  the merged confidence is the *highest* individual observation's
  confidence with a +10% agreement bonus (capped at 1.0) — not an additive
  stack that could exceed 1.0.
- **`candidate_id` is deterministic**, derived via `uuid5` from the first
  available email (falling back to name, then a random `uuid4` only if no
  identity anchor exists at all). Re-running the pipeline on the same
  inputs always produces the same id — required for "stable join/dedup
  key across runs" in the canonical schema.
- **Default country code for phone normalization is hardcoded to `+91`**
  for bare 10-digit numbers, since all sample sources are India-based.
  A production version would infer this from the candidate's resolved
  `location.country` instead — flagged explicitly in `utils.py` as a
  named constant (`DEFAULT_COUNTRY_CODE`) for easy review/extension.
- **The projection schema is built fresh per config** (`build_projection_schema`),
  not reused from the canonical schema, per Step 1 §6: "validated against
  a JSON Schema built from the requested config, not the internal
  canonical schema." Required-ness of each projected field tracks the
  config's `on_missing` policy — fields are required unless
  `on_missing: "omit"`, since an omittable field may legitimately be
  absent from the output.
- **Regex-based extraction for unstructured text** was chosen over an NLP
  library or LLM call to keep the solution dependency-light, deterministic,
  and fully explainable line-by-line in review — appropriate for this
  assessment's two sample text formats. See "Descoped" for what a
  production system would add here.

## 7. Edge cases implemented (Step 1 §7 → test coverage)

| Edge case | Implementation | Test |
|---|---|---|
| Conflicting emails across sources | Unioned in `emails[]`; provenance shows source + confidence per entry | `test_emails_are_unioned_across_sources` |
| Malformed/unparseable phone number | `normalize_phone_e164` returns `None`; discarded from output list, raw value kept in `provenance.raw` with `note: "discarded_unparseable"` | `test_malformed_phone_discarded_but_not_crash` |
| Duplicate skills (casing/aliases) | `skill_dictionary.json` canonicalizes; confidences merged via max+bonus, not summed | `test_skills_deduped_and_not_summed` |
| Missing/absent source | Adapter returns `[]`; pipeline proceeds with reduced `overall_confidence` | `test_missing_resume_file_returns_empty_list_not_exception` |
| Corrupted/truncated JSON | `utils.load_json_file` catches `JSONDecodeError`, adapter returns `[]`, run continues | `test_corrupted_json_returns_empty_list_not_exception` |
| Unknown/unmapped country string | `normalize_country` returns `None` for unrecognized values | `test_unknown_country_returns_none` |
| Overlapping work experience dates | Both entries kept; `overlapping: true` flag set on both via pairwise date-range check | `test_overlapping_experience_flagged_not_dropped` |
| Config references unknown canonical path | `main.py` validates every `"from"` path against the canonical field set at config-load time, before running the pipeline | manual: try `{"from": "not_a_real_field", ...}` in a config |
| Pipeline with zero usable sources | `build_canonical_record` still returns a schema-valid record with `overall_confidence: 0.0` rather than raising | `test_pipeline_does_not_crash_with_only_a_corrupted_source` |

## 8. Assumptions

- All sample candidates describe **one person per pipeline run** — there is
  no cross-candidate deduplication pass (see "Descoped").
- Dates without an explicit day (`"Jan 2025"`) normalize to `YYYY-MM`
  rather than guessing a day-of-month; this is intentional, not a bug —
  inventing a day would imply false precision.
- The recruiter-notes source is treated as the lowest-trust source (0.50)
  per the Step 1 trust table, reflecting that it's free-text, sometimes
  verbal-secondhand information.
- "Present"/"current" employment end dates are treated as a sentinel
  value (the string `"present"`), not converted to today's date, so the
  output stays deterministic across runs regardless of when it's executed.

## 9. Descoped (explicitly, under time pressure)

- **Cross-candidate batch processing / match-key deduplication.** The
  Step 1 design's match key (`email ∪ phone ∪ fuzzy name+company`) is
  used implicitly within a single candidate's sources here; grouping raw
  records from a multi-candidate batch into per-candidate bundles before
  this pipeline runs is the next logical extension, not implemented.
- **A web/CLI input surface beyond argparse.** The CLI is the full
  input/output surface; no separate REST API or UI was built, per the
  assessment's "lower priority" note on this requirement.
- **Fuzzy name+company matching** for scalar conflict resolution beyond
  exact-string source-trust comparison — out of scope for a
  single-candidate, three-source assessment input.

## 10. Real-world extensions (optional, beyond assessment scope)

The assessment's core deliverable (above) intentionally uses lightweight,
dependency-free sample sources (ATS JSON, plain-text resume, plain-text
recruiter notes) so the pipeline is fully runnable and reviewable with no
external setup. **`adapters_real_world.py`** adds the production-shaped
sources called out as a natural next step — PDF/DOCX resumes, a real ATS
CSV export, and LinkedIn/GitHub API integrations — kept in their own file
so the core 3-file architecture (`main.py` / `pipeline.py` / `utils.py`)
stays exactly as designed for Step 1/2 and untouched by these additions.

**Install the extra dependencies** (only needed for these sources):

```bash
pip install -r requirements-extended.txt
```

**Run with extended sources**, mixed freely with or instead of the core ones:

```bash
python main.py \
  --resume-pdf sample_inputs_extended/resume_source.pdf \
  --resume-docx sample_inputs_extended/resume_source.docx \
  --ats-csv sample_inputs_extended/ats_export.csv \
  --config configs/default_config.json \
  --out outputs/output_real_world.json \
  --canonical-out outputs/canonical_record_real_world.json
```

GitHub and LinkedIn (require network access and, for LinkedIn, an OAuth token
your own auth flow already obtained — see note below):

```bash
python main.py \
  --github-username someuser \
  --linkedin-id someprofile --linkedin-token "$LINKEDIN_ACCESS_TOKEN" \
  --config configs/default_config.json \
  --out outputs/output_real_world.json
```

| New source | Adapter | New trust tier used | Notes |
|---|---|---|---|
| PDF resume | `adapt_resume_pdf` (pdfplumber) | `resume_pdf` (treated like `resume`, 0.70) | Extracts text, then delegates to the same regex parser as the assessment's `.txt` resume adapter — no duplicated parsing logic. Falls back gracefully (logs + returns `[]`) on scanned/image PDFs with no extractable text. |
| DOCX resume | `adapt_resume_docx` (python-docx) | `resume_docx` (0.70) | Same delegation strategy as the PDF adapter. |
| Real ATS CSV | `adapt_ats_csv` | `recruiter_csv` (0.90, per Step 1's trust table) | Column-mapped via `ATS_CSV_COLUMN_MAP` — the one place to edit per ATS vendor (Greenhouse/Lever/Workday export columns differ). |
| LinkedIn profile | `adapt_linkedin_api` | `linkedin_profile` (0.80) | Calls the official LinkedIn API only — **does not scrape**, since scraping LinkedIn violates its Terms of Service. Requires an OAuth access token the caller already holds; the adapter does not perform auth itself. The default `/me` scope only returns name/headline/profile URL — work history and skills need additional partner-program scopes, noted inline in the code. |
| GitHub profile | `adapt_github_api` | `github_api` (0.65) | Uses GitHub's public REST API (no auth required for public profiles; pass a token to raise the rate limit). Infers a coarse skill list from repo languages, tagged with a new `"inferred"` extraction method — explicitly lower-confidence than a direct field read, since "used a language in a repo" is weaker evidence than self-reported skills. |

**How it plugs in without touching the core pipeline:** `pipeline.build_canonical_record`
takes two new optional parameters — `extra_adapters` (a `{source_key: adapter_fn}`
dict for file-based sources) and `extra_observations` (a pre-built list of
`FieldObservation`, for the API adapters that take a username/profile id instead
of a file path). `main.py` lazily imports `adapters_real_world` only if an
extended flag is actually used, so the core assessment pipeline never requires
`pdfplumber`/`python-docx`/`requests` at all. Every extended adapter follows the
exact same contract as the core adapters — never raises, returns `[]` on any
failure, logs what happened — so they drop straight into the existing
merge/conflict/confidence/provenance/projection/validation stages with zero
changes to that logic.

Tests for these live separately in `tests/test_adapters_real_world.py` and
skip automatically if the optional dependencies aren't installed, so
`pytest tests/` still passes cleanly with only `requirements.txt` installed.

