# Candidate Profile Transformation Pipeline

A pipeline that takes candidate data from multiple sources (structured + unstructured), normalizes it, merges it into one canonical profile with provenance and confidence scores, and outputs schema-valid JSON shaped by a runtime config. built in python .
## Setup

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Python 3.9+. Only third-party dependency: `jsonschema`.

## Run

```bash
# Default projection (full canonical schema)
python main.py \
  --ats sample_inputs/ats_source.json \
  --resume sample_inputs/resume_source.txt \
  --recruiter-notes sample_inputs/recruiter_notes.txt \
  --config configs/default_config.json \
  --out outputs/output_default.json \
  --canonical-out outputs/canonical_record.json

# Custom projection (search_card -- renamed/trimmed view, same data)
python main.py \
  --ats sample_inputs/ats_source.json \
  --resume sample_inputs/resume_source.txt \
  --recruiter-notes sample_inputs/recruiter_notes.txt \
  --config configs/search_card_config.json \
  --out outputs/output_search_card.json
```

All three source flags are independently optional (at least one required). Missing or corrupted files degrade gracefully instead of crashing.

## Test

```bash
python -m pytest tests/ -v
```

31 tests: normalization, merge/conflict resolution, missing/corrupted-source handling, projection.

## Project structure

```
main.py        # CLI entry point
pipeline.py    # adapters -> merge -> conflict resolution -> confidence -> provenance -> projection
utils.py       # normalization + schema validation helpers
sample_inputs/ # ATS JSON (structured), resume + recruiter notes (unstructured), a corrupted file
configs/       # default + custom projection configs, skill dictionary
schemas/       # canonical JSON Schema
outputs/       # sample run outputs
tests/
```

`adapters_real_world.py` (optional, see below) is a separate fourth file -- it doesn't touch the core three.

## How it maps to the Step 1 design

Detect -> parse (adapter) -> extract -> normalize -> merge -> conflict resolution -> confidence -> provenance -> projection -> validation -> output. Each stage lives in `pipeline.py`; `main.py` orchestrates; `utils.py` holds the normalization functions (phone -> E.164, dates -> ISO, skills -> canonical names, emails, countries).

**Merge policy:** list fields (emails, phones, skills, experience, education) are unioned, nothing dropped. Scalar fields (name, headline, location) are resolved by source trust score, with the losing value kept in provenance as an alternate. Skill confidences are merged via max + agreement bonus, never summed.

## Edge cases handled

Conflicting emails (unioned), malformed phone numbers (discarded to null, raw kept in provenance), duplicate/aliased skills (canonicalized), missing source files (adapter returns empty, pipeline continues with reduced confidence), corrupted JSON (caught, logged, run continues), unknown country strings (set to null), overlapping work experience (both kept, flagged), unknown config field paths (fail fast at load time), and zero usable sources (still returns a valid record at 0 confidence). All covered by tests.

## Assumptions & scope

- One candidate per pipeline run -- no cross-candidate batch dedup.
- Dates without a day (`"Jan 2025"`) stay at `YYYY-MM` precision rather than guessing a day.
- "Present" employment end dates stay as the literal string, not today's date, so output is deterministic.
- Descoped under time pressure: cross-candidate batch processing, a web API/UI beyond the CLI, fuzzy name+company matching.

## Real-world extensions (optional)

`adapters_real_world.py` adds production-shaped sources beyond the assessment's scope: PDF/DOCX resumes (pdfplumber/python-docx), a real ATS CSV export, and LinkedIn/GitHub API integrations. Install with `pip install -r requirements-extended.txt`, then add flags like `--resume-pdf`, `--resume-docx`, `--ats-csv`, `--github-username`, or `--linkedin-id`/`--linkedin-token` to any run -- these mix freely with the core sources. Every extended adapter follows the same never-crash, log-and-return-empty contract as the core ones, so they plug into the existing merge/confidence/provenance logic unchanged. Tests for these live in `tests/test_adapters_real_world.py` and skip automatically if the extra dependencies aren't installed.
