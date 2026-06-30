"""
adapters_real_world.py

Extended source adapters for real-world inputs, kept in a separate file
from the assessment-scope pipeline so the core 3-file architecture
(main.py / pipeline.py / utils.py) stays exactly as designed for Step 1/2.

These adapters plug into the same `FieldObservation` contract used by
pipeline.py's `adapt_ats_json` / `adapt_resume_text` / `adapt_recruiter_notes`,
so they drop straight into the existing merge/conflict/confidence/provenance
machinery with zero changes to that logic. This file only adds new ways to
*produce* observations -- it does not touch how they're merged.

What's here:
    - adapt_resume_pdf(path, skill_dictionary)     PDF resume -> observations
    - adapt_resume_docx(path, skill_dictionary)     DOCX resume -> observations
    - adapt_linkedin_api(profile_url_or_id, ...)    LinkedIn profile -> observations
    - adapt_github_api(username, ...)               GitHub profile -> observations
    - adapt_ats_csv(path, skill_dictionary)         Real ATS CSV export -> observations

Each adapter follows the same contract as the core pipeline adapters:
    - never raises; on any failure, logs and returns []
    - returns a list of pipeline.FieldObservation
    - tags every observation with (source, method) so trust/quality scoring
      and provenance "just work" through the existing merge logic

Optional dependencies (only required if you actually use the corresponding
adapter):
    pdfplumber   - PDF text extraction        (adapt_resume_pdf)
    python-docx  - DOCX text extraction        (adapt_resume_docx)
    requests     - HTTP calls for the API adapters

These are NOT in requirements.txt by default (the assessment's sample
inputs don't need them) -- see requirements-extended.txt. Each adapter
checks for its dependency at call time and fails gracefully (returns [],
logs a clear message) if it's missing, rather than crashing the whole run.
"""

import csv
import os

import pipeline
import utils


# ---------------------------------------------------------------------------
# PDF resume adapter
# ---------------------------------------------------------------------------


def adapt_resume_pdf(path, skill_dictionary):
    """
    Real-world PDF resume adapter.

    Extracts text from the PDF with pdfplumber, then reuses the exact same
    regex-based section/field parsing as the assessment's text-resume
    adapter (pipeline.adapt_resume_text) by writing the extracted text to
    a temp .txt file and delegating to it. This avoids duplicating the
    resume-parsing logic in two places.

    In a production system you'd likely swap the regex parser for a
    layout-aware or ML-based resume parser, since real resumes vary far
    more in structure than the assessment's single sample format -- but
    the adapter boundary (PDF bytes in, FieldObservation list out) stays
    the same either way.
    """
    if not os.path.exists(path):
        print(f"[adapter:resume_pdf] File not found: {path} -- continuing with empty record")
        return []

    try:
        import pdfplumber
    except ImportError:
        print(
            "[adapter:resume_pdf] pdfplumber is not installed. "
            "Run `pip install -r requirements-extended.txt` to enable PDF resume parsing. "
            "Continuing with empty record."
        )
        return []

    try:
        text_parts = []
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    text_parts.append(page_text)
        full_text = "\n".join(text_parts).strip()
    except Exception as exc:  # noqa: BLE001 - any pdfplumber failure should degrade, not crash
        print(f"[adapter:resume_pdf] Failed to extract text from {path}: {exc} -- continuing with empty record")
        return []

    if not full_text:
        print(f"[adapter:resume_pdf] No extractable text in {path} (likely a scanned/image PDF) -- "
              f"continuing with empty record. A production system would route this to OCR.")
        return []

    observations = _parse_resume_text_to_observations(full_text, skill_dictionary, source="resume_pdf")
    return observations


# ---------------------------------------------------------------------------
# DOCX resume adapter
# ---------------------------------------------------------------------------

def adapt_resume_docx(path, skill_dictionary):
    """
    Real-world DOCX resume adapter. Same delegation strategy as the PDF
    adapter: extract plain text, then reuse the shared text-parsing logic.
    """
    if not os.path.exists(path):
        print(f"[adapter:resume_docx] File not found: {path} -- continuing with empty record")
        return []

    try:
        import docx  # python-docx
    except ImportError:
        print(
            "[adapter:resume_docx] python-docx is not installed. "
            "Run `pip install -r requirements-extended.txt` to enable DOCX resume parsing. "
            "Continuing with empty record."
        )
        return []

    try:
        document = docx.Document(path)
        full_text = "\n".join(p.text for p in document.paragraphs if p.text.strip())
    except Exception as exc:  # noqa: BLE001 - malformed/corrupted docx should degrade, not crash
        print(f"[adapter:resume_docx] Failed to extract text from {path}: {exc} -- continuing with empty record")
        return []

    if not full_text.strip():
        print(f"[adapter:resume_docx] No extractable text in {path} -- continuing with empty record")
        return []

    return _parse_resume_text_to_observations(full_text, skill_dictionary, source="resume_docx")


def _parse_resume_text_to_observations(text, skill_dictionary, source):
    """
    Shared regex-based field extraction for any resume that's already been
    reduced to plain text (PDF, DOCX, or .txt). Delegates to the same
    pattern logic as pipeline.adapt_resume_text by writing the text to a
    temp file and reusing that adapter's extraction, then re-tagging the
    resulting observations with the real source name and a slightly lower
    trust score (PDF/DOCX text extraction is noisier than a clean .txt
    file -- column layouts, headers/footers, and tables often interleave
    text unpredictably).
    """
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8") as tmp:
        tmp.write(text)
        tmp_path = tmp.name

    try:
        raw_observations = pipeline.adapt_resume_text(tmp_path, skill_dictionary)
    finally:
        os.unlink(tmp_path)

    retagged = []
    for obs in raw_observations:
        retagged.append(pipeline.FieldObservation(
            field=obs.field, value=obs.value, source=source,
            method="regex_extraction", raw=obs.raw,
        ))
    return retagged


# ---------------------------------------------------------------------------
# LinkedIn API adapter
# ---------------------------------------------------------------------------

def adapt_linkedin_api(profile_identifier, access_token, skill_dictionary):
    """
    Real-world LinkedIn adapter, gated on an OAuth access token the caller
    must already hold (LinkedIn's API requires a partner/developer
    application and member consent -- there is no public scrape-friendly
    endpoint, and scraping LinkedIn directly violates their Terms of
    Service, so this adapter only ever calls the official API).

    `profile_identifier` and `access_token` are expected to come from your
    own OAuth flow upstream of this pipeline; this function does not
    perform authentication itself.

    Returns [] gracefully on any auth failure, rate limit, or missing
    `requests` dependency -- never raises, consistent with every other
    adapter in this pipeline.
    """
    if not access_token:
        print("[adapter:linkedin_api] No access token provided -- skipping LinkedIn source. "
              "LinkedIn's API requires OAuth; see README 'Real-world extensions' section.")
        return []

    try:
        import requests
    except ImportError:
        print(
            "[adapter:linkedin_api] `requests` is not installed. "
            "Run `pip install -r requirements-extended.txt`. Continuing with empty record."
        )
        return []

    source = "linkedin_profile"
    method = "structured_field"

    try:
        response = requests.get(
            "https://api.linkedin.com/v2/me",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"projection": "(id,localizedFirstName,localizedLastName,headline)"},
            timeout=10,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001 - any network/auth/parse failure should degrade
        print(f"[adapter:linkedin_api] Request failed for '{profile_identifier}': {exc} -- "
              f"continuing with empty record")
        return []

    observations = []
    first = data.get("localizedFirstName")
    last = data.get("localizedLastName")
    if first or last:
        full_name = " ".join(p for p in (first, last) if p)
        observations.append(pipeline.FieldObservation("full_name", full_name, source, method))

    headline = data.get("headline")
    if headline:
        observations.append(pipeline.FieldObservation("headline", headline, source, method))

    profile_url = f"https://linkedin.com/in/{profile_identifier}"
    observations.append(pipeline.FieldObservation("links.linkedin", profile_url, source, method))

    # NOTE: LinkedIn's standard v2 API does not expose work history, skills,
    # or education without additional partner-program scopes (e.g. the
    # restricted "r_fullprofile" family). A production integration would
    # request those scopes explicitly and extend this adapter once granted;
    # this stub demonstrates the wiring and degrades to the fields the
    # default `/me` scope actually returns.

    return observations


# ---------------------------------------------------------------------------
# GitHub API adapter
# ---------------------------------------------------------------------------

def adapt_github_api(username, skill_dictionary, access_token=None):
    """
    Real-world GitHub adapter using the public GitHub REST API.

    Unlike LinkedIn, GitHub's user/repo data is publicly readable without
    auth (subject to a much lower unauthenticated rate limit -- pass
    `access_token` to raise it). Pulls profile fields directly and infers
    a coarse skill list from the languages used across the user's repos,
    each tagged with method "inferred" (lower trust than a direct field
    read, since "uses a language in a repo" is a weaker signal than the
    candidate self-reporting a skill).
    """
    try:
        import requests
    except ImportError:
        print(
            "[adapter:github_api] `requests` is not installed. "
            "Run `pip install -r requirements-extended.txt`. Continuing with empty record."
        )
        return []

    source = "github_api"
    headers = {"Authorization": f"token {access_token}"} if access_token else {}

    try:
        profile_resp = requests.get(f"https://api.github.com/users/{username}", headers=headers, timeout=10)
        profile_resp.raise_for_status()
        profile = profile_resp.json()
    except Exception as exc:  # noqa: BLE001 - network/404/rate-limit should degrade, not crash
        print(f"[adapter:github_api] Request failed for user '{username}': {exc} -- continuing with empty record")
        return []

    observations = []

    if profile.get("name"):
        observations.append(pipeline.FieldObservation("full_name", profile["name"], source, "structured_field"))

    if profile.get("bio"):
        observations.append(pipeline.FieldObservation("headline", profile["bio"], source, "structured_field"))

    if profile.get("location"):
        # GitHub's location is a single free-text field, not structured city/region/country,
        # so it maps only to city -- a real implementation might geocode it for full precision.
        observations.append(pipeline.FieldObservation("location.city", profile["location"], source, "structured_field"))

    observations.append(pipeline.FieldObservation(
        "links.github", profile.get("html_url", f"https://github.com/{username}"), source, "structured_field",
    ))

    try:
        repos_resp = requests.get(
            f"https://api.github.com/users/{username}/repos",
            headers=headers, params={"per_page": 100, "sort": "updated"}, timeout=10,
        )
        repos_resp.raise_for_status()
        repos = repos_resp.json()
    except Exception as exc:  # noqa: BLE001
        print(f"[adapter:github_api] Could not fetch repos for '{username}': {exc} -- skipping skill inference")
        repos = []

    languages_seen = {}
    for repo in repos:
        lang = repo.get("language")
        if lang:
            languages_seen[lang] = languages_seen.get(lang, 0) + 1

    for lang in languages_seen:
        canonical = utils.normalize_skill_name(lang, skill_dictionary)
        observations.append(pipeline.FieldObservation(
            "skills", canonical, source, "inferred", raw=lang,
        ))

    return observations


# ---------------------------------------------------------------------------
# Real ATS CSV adapter
# ---------------------------------------------------------------------------

# Maps expected CSV column headers to canonical fields. Real ATS exports
# (Greenhouse, Lever, Workday, etc.) vary in their exact column names; this
# map is the single place to adjust per-vendor if you swap export sources.
ATS_CSV_COLUMN_MAP = {
    "full_name": "full_name",
    "email": "emails",
    "phone": "phones",
    "city": "location.city",
    "state": "location.region",
    "country": "location.country",
    "linkedin_url": "links.linkedin",
    "current_title": "headline",
    "years_of_experience": "years_experience",
    "skills": "skills",  # expected as a single comma-separated cell
}


def adapt_ats_csv(path, skill_dictionary):
    """
    Real-world ATS CSV export adapter (the structured-CSV sibling to
    pipeline.adapt_ats_json, for ATS systems that export CSV/spreadsheet
    reports rather than JSON, e.g. Greenhouse/Lever candidate reports).

    Expects one row per candidate, one column per ATS_CSV_COLUMN_MAP key.
    Degrades gracefully: missing file, missing columns, or a malformed row
    all log and continue rather than raising, matching the "adapter
    returns empty result set" contract used everywhere else in this
    pipeline.
    """
    if not os.path.exists(path):
        print(f"[adapter:ats_csv] File not found: {path} -- continuing with empty record")
        return []

    source = "recruiter_csv"
    method = "structured_field"
    observations = []

    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
    except (csv.Error, UnicodeDecodeError, OSError) as exc:
        print(f"[adapter:ats_csv] Failed to read {path}: {exc} -- continuing with empty record")
        return []

    if not rows:
        print(f"[adapter:ats_csv] No data rows in {path} -- continuing with empty record")
        return []

    # Single-candidate pipeline (matches the rest of this project's scope,
    # per README §5): take the first row. A multi-candidate batch runner
    # would loop over `rows` and call build_canonical_record once per row.
    row = rows[0]

    missing_columns = [col for col in ATS_CSV_COLUMN_MAP if col not in row]
    if missing_columns:
        print(f"[adapter:ats_csv] Warning: expected columns missing from {path}: {missing_columns} "
              f"-- proceeding with whatever columns are present")

    for column, canonical_field in ATS_CSV_COLUMN_MAP.items():
        raw_value = row.get(column, "").strip()
        if not raw_value:
            continue

        if canonical_field == "emails":
            normalized = utils.normalize_email(raw_value)
            observations.append(pipeline.FieldObservation("emails", normalized, source, method, raw=raw_value))
        elif canonical_field == "phones":
            normalized = utils.normalize_phone_e164(raw_value)
            observations.append(pipeline.FieldObservation("phones", normalized, source, method, raw=raw_value))
        elif canonical_field == "location.country":
            normalized = utils.normalize_country(raw_value)
            observations.append(pipeline.FieldObservation("location.country", normalized, source, method, raw=raw_value))
        elif canonical_field == "years_experience":
            try:
                observations.append(pipeline.FieldObservation("years_experience", float(raw_value), source, method))
            except ValueError:
                print(f"[adapter:ats_csv] Could not parse years_of_experience value '{raw_value}' -- skipping field")
        elif canonical_field == "skills":
            for raw_skill in raw_value.split(","):
                raw_skill = raw_skill.strip()
                if raw_skill:
                    canonical = utils.normalize_skill_name(raw_skill, skill_dictionary)
                    observations.append(pipeline.FieldObservation("skills", canonical, source, method, raw=raw_skill))
        else:
            observations.append(pipeline.FieldObservation(canonical_field, raw_value, source, method))

    return observations


# ---------------------------------------------------------------------------
# Registry: lets main.py opt into these without pipeline.py knowing about
# optional dependencies at import time.
# ---------------------------------------------------------------------------

EXTENDED_ADAPTERS = {
    "resume_pdf": adapt_resume_pdf,
    "resume_docx": adapt_resume_docx,
    "ats_csv": adapt_ats_csv,
    # linkedin_api and github_api are wired separately in main.py since they
    # need extra args (access_token / username) beyond (path, skill_dictionary).
}
