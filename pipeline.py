"""
pipeline.py

Implements the pipeline described in the Step 1 design:

    detect -> parse (adapter) -> extract -> normalize/canonical-map ->
    merge -> conflict resolution -> confidence -> provenance ->
    projection (runtime config) -> schema validation -> output

Each stage is a plain function. Source adapters are the only place that
know about a given source's raw shape; everything downstream of
`extract_candidate_record` operates purely on a common intermediate
"field observation" representation, so merge/conflict logic never needs
to know whether a value came from JSON or free text.
"""

import os
import re
import uuid

import utils

# ---------------------------------------------------------------------------
# Source trust scores (Step 1, section 3)
# ---------------------------------------------------------------------------

SOURCE_TRUST = {
    "ats_json": 0.95,
    "recruiter_csv": 0.90,
    "linkedin_profile": 0.80,
    "resume": 0.70,
    "github_api": 0.65,
    "recruiter_notes": 0.50,
}

EXTRACTION_METHOD_QUALITY = {
    "structured_field": 1.0,   # direct field read from structured JSON/CSV
    "regex_extraction": 0.75,  # parsed from free text via regex/heuristics
}


# ---------------------------------------------------------------------------
# Field observation: the common currency between adapters and the merger
# ---------------------------------------------------------------------------

class FieldObservation:
    """
    A single observed value for one canonical field, from one source.

    This is intentionally a thin data holder (not a behavior-bearing class)
    so adapters can construct it directly and the merger can reason about
    lists of these without any source-specific knowledge.
    """

    def __init__(self, field, value, source, method, raw="__unset__"):
        self.field = field          # canonical field name, e.g. "headline"
        self.value = value          # normalized value (already cleaned)
        self.source = source        # source identifier, e.g. "ats_json"
        self.method = method        # "structured_field" | "regex_extraction"
        # If the adapter didn't explicitly pass a raw value, fall back to the
        # normalized value itself rather than None -- provenance should always
        # show *something* unless the raw input genuinely couldn't be captured.
        self.raw = value if raw == "__unset__" else raw

    def trust_score(self):
        return SOURCE_TRUST.get(self.source, 0.5)

    def method_quality(self):
        return EXTRACTION_METHOD_QUALITY.get(self.method, 0.75)


# ---------------------------------------------------------------------------
# Stage: detect + parse (adapter) + extract + normalize, per source type
# ---------------------------------------------------------------------------

def adapt_ats_json(path, skill_dictionary):
    """
    Structured source adapter for ATS JSON exports.

    Returns a list of FieldObservation. On a missing/corrupted file, returns
    an empty list rather than raising (Step 1: "adapter returns an empty
    result set rather than raising, and the run logs and continues").
    """
    data, error = utils.load_json_file(path)
    if error:
        print(f"[adapter:ats_json] {error} -- continuing with empty record")
        return []

    candidate = data.get("candidate", {})
    if not candidate:
        return []

    source = "ats_json"
    method = "structured_field"
    observations = []

    def add(field, value, raw=None):
        if value is not None and value != "":
            observations.append(FieldObservation(field, value, source, method, raw=raw if raw is not None else value))

    add("full_name", candidate.get("name"))
    add("emails", utils.normalize_email(candidate.get("email_address")), raw=candidate.get("email_address"))

    raw_phone = candidate.get("phone")
    add("phones", utils.normalize_phone_e164(raw_phone), raw=raw_phone)

    add("location.city", candidate.get("city"))
    add("location.region", candidate.get("state"))
    add("location.country", utils.normalize_country(candidate.get("country")), raw=candidate.get("country"))

    add("links.linkedin", candidate.get("linkedin_url"))
    add("headline", candidate.get("current_title"))
    add("years_experience", candidate.get("total_experience_years"))

    for raw_skill in candidate.get("skill_tags", []):
        canonical = utils.normalize_skill_name(raw_skill, skill_dictionary)
        observations.append(FieldObservation("skills", canonical, source, method, raw=raw_skill))

    experience_entries = []
    for job in candidate.get("work_history", []):
        experience_entries.append({
            "company": job.get("employer"),
            "title": job.get("job_title"),
            "start": utils.normalize_date(job.get("start_date")),
            "end": utils.normalize_date(job.get("end_date")),
            "summary": job.get("description"),
        })
    if experience_entries:
        observations.append(FieldObservation("experience", experience_entries, source, method))

    education_entries = []
    for edu in candidate.get("education_history", []):
        education_entries.append({
            "institution": edu.get("school"),
            "degree": edu.get("degree_name"),
            "field": edu.get("major"),
            "end_year": edu.get("graduation_year"),
        })
    if education_entries:
        observations.append(FieldObservation("education", education_entries, source, method))

    return observations


# --- Unstructured text adapters --------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d[\d\-\s]{7,}\d)")
_LINKEDIN_RE = re.compile(r"(https?://)?(www\.)?linkedin\.com/in/[A-Za-z0-9\-_/]+", re.IGNORECASE)
_GITHUB_RE = re.compile(r"(https?://)?(www\.)?github\.com/[A-Za-z0-9\-_/]+", re.IGNORECASE)
_PORTFOLIO_RE = re.compile(r"(https?://)?[A-Za-z0-9\-]+\.(dev|me|io)(/[A-Za-z0-9\-_/]*)?", re.IGNORECASE)


def _extract_first(pattern, text):
    match = pattern.search(text)
    return match.group(0) if match else None


def adapt_resume_text(path, skill_dictionary):
    """
    Unstructured source adapter for a plain-text resume.

    Uses simple line-anchored regex extraction (deliberately lightweight --
    see README "Descoped" section for what a production NLP/PDF-aware
    extractor would add). Returns [] on a missing file.
    """
    if not os.path.exists(path):
        print(f"[adapter:resume] File not found: {path} -- continuing with empty record")
        return []

    with open(path, "r", encoding="utf-8") as f:
        text = f.read()

    source = "resume"
    method = "regex_extraction"
    observations = []

    name_match = re.match(r"^(.+)$", text.strip().splitlines()[0])
    if name_match:
        observations.append(FieldObservation("full_name", name_match.group(1).strip(), source, method))

    for raw_email in _EMAIL_RE.findall(text):
        normalized = utils.normalize_email(raw_email)
        if normalized:
            observations.append(FieldObservation("emails", normalized, source, method, raw=raw_email))

    phone_match = re.search(r"Phone:\s*(.+)", text)
    if phone_match:
        raw_phone = phone_match.group(1).strip()
        normalized_phone = utils.normalize_phone_e164(raw_phone)
        observations.append(FieldObservation("phones", normalized_phone, source, method, raw=raw_phone))

    github = _extract_first(_GITHUB_RE, text)
    if github:
        observations.append(FieldObservation("links.github", github if github.startswith("http") else "https://" + github, source, method))

    portfolio_match = re.search(r"Portfolio:\s*(\S+)", text)
    if portfolio_match:
        observations.append(FieldObservation("links.portfolio", portfolio_match.group(1).strip(), source, method))

    location_match = re.search(r"Location:\s*(.+)", text)
    if location_match:
        parts = [p.strip() for p in location_match.group(1).split(",")]
        if len(parts) >= 1:
            observations.append(FieldObservation("location.city", parts[0], source, method))
        if len(parts) >= 2:
            observations.append(FieldObservation("location.region", parts[1], source, method))
        if len(parts) >= 3:
            country = utils.normalize_country(parts[2])
            observations.append(FieldObservation("location.country", country, source, method, raw=parts[2]))

    skills_match = re.search(r"SKILLS\s*\n(.+)", text)
    if skills_match:
        raw_skills_line = skills_match.group(1)
        for raw_skill in raw_skills_line.split(","):
            raw_skill = raw_skill.strip()
            if raw_skill:
                canonical = utils.normalize_skill_name(raw_skill, skill_dictionary)
                observations.append(FieldObservation("skills", canonical, source, method, raw=raw_skill))

    summary_match = re.search(r"SUMMARY\s*\n(.+?)\n\n", text, re.DOTALL)
    if summary_match:
        observations.append(FieldObservation("headline", summary_match.group(1).strip().splitlines()[0], source, method))

    experience_block_match = re.search(r"EXPERIENCE\s*\n(.+?)\n\nEDUCATION", text, re.DOTALL)
    experience_entries = []
    if experience_block_match:
        block = experience_block_match.group(1).strip()
        entries = block.split("\n\n")
        for entry in entries:
            lines = [line for line in entry.strip().splitlines() if line.strip()]
            if len(lines) < 2:
                continue
            header = lines[0]
            date_line = lines[1]
            summary_lines = lines[2:]
            if " - " in header:
                company, title = [p.strip() for p in header.split(" - ", 1)]
            else:
                company, title = header.strip(), None
            date_match = re.match(r"(.+?)\s*-\s*(.+)", date_line)
            start = utils.normalize_date(date_match.group(1).strip()) if date_match else None
            end = utils.normalize_date(date_match.group(2).strip()) if date_match else None
            experience_entries.append({
                "company": company,
                "title": title,
                "start": start,
                "end": end,
                "summary": " ".join(summary_lines).strip() or None,
            })
    if experience_entries:
        observations.append(FieldObservation("experience", experience_entries, source, method))

    education_match = re.search(r"EDUCATION\s*\n(.+)", text, re.DOTALL)
    education_entries = []
    if education_match:
        for line in education_match.group(1).strip().splitlines():
            line = line.strip()
            if not line:
                continue
            # "VIT Vellore - B.Tech in Computer Science, 2026"
            m = re.match(r"(.+?)\s*-\s*(.+?)\s+in\s+(.+?),\s*(\d{4})", line)
            if m:
                education_entries.append({
                    "institution": m.group(1).strip(),
                    "degree": m.group(2).strip(),
                    "field": m.group(3).strip(),
                    "end_year": int(m.group(4)),
                })
    if education_entries:
        observations.append(FieldObservation("education", education_entries, source, method))

    return observations


def adapt_recruiter_notes(path, skill_dictionary):
    """
    Unstructured source adapter for free-text recruiter notes.

    Demonstrates the lowest-trust source (0.50) and is the primary source
    of the deliberately malformed phone number used to exercise the
    "malformed phone -> discarded to null, raw preserved" edge case.
    """
    if not os.path.exists(path):
        print(f"[adapter:recruiter_notes] File not found: {path} -- continuing with empty record")
        return []

    with open(path, "r", encoding="utf-8") as f:
        text = f.read()

    source = "recruiter_notes"
    method = "regex_extraction"
    observations = []

    for raw_email in _EMAIL_RE.findall(text):
        normalized = utils.normalize_email(raw_email)
        if normalized:
            observations.append(FieldObservation("emails", normalized, source, method, raw=raw_email))

    phone_match = re.search(r"Phone[^:]*:\s*(.+)", text)
    if phone_match:
        raw_phone = phone_match.group(1).strip()
        normalized_phone = utils.normalize_phone_e164(raw_phone)
        observations.append(FieldObservation("phones", normalized_phone, source, method, raw=raw_phone))

    linkedin = _extract_first(_LINKEDIN_RE, text)
    if linkedin:
        observations.append(FieldObservation("links.linkedin", linkedin if linkedin.startswith("http") else "https://" + linkedin, source, method))

    country_match = re.search(r"Country:\s*(.+)", text)
    if country_match:
        raw_country = country_match.group(1).strip()
        observations.append(FieldObservation("location.country", utils.normalize_country(raw_country), source, method, raw=raw_country))

    years_match = re.search(r"(\d+(?:\.\d+)?)\s+years?\s+of\s+(?:internship\s+)?experience", text, re.IGNORECASE)
    if years_match:
        observations.append(FieldObservation("years_experience", float(years_match.group(1)), source, method))

    skills_match = re.search(r"strong skills in\s+(.+?)(?:,?\s+and\s+is)", text)
    if skills_match:
        for raw_skill in re.split(r",\s*|\s+and\s+", skills_match.group(1)):
            raw_skill = raw_skill.strip()
            if raw_skill:
                canonical = utils.normalize_skill_name(raw_skill, skill_dictionary)
                observations.append(FieldObservation("skills", canonical, source, method, raw=raw_skill))

    return observations


# ---------------------------------------------------------------------------
# Stage: merge + conflict resolution (Step 1, section 3)
# ---------------------------------------------------------------------------

LIST_FIELDS = {"emails", "phones", "skills", "experience", "education"}
LINK_FIELDS = {"links.linkedin", "links.github", "links.portfolio"}
SCALAR_FIELDS = {
    "full_name", "headline", "years_experience",
    "location.city", "location.region", "location.country",
}


def compute_confidence(observation, agreement_bonus=0.0):
    """confidence = source_trust x extraction_method_quality x (1 + agreement_bonus), capped at 1.0."""
    base = observation.trust_score() * observation.method_quality()
    return round(min(base * (1 + agreement_bonus), 1.0), 3)


def merge_observations(all_observations):
    """
    Merge a flat list of FieldObservation (across all sources) into the
    canonical record, applying the Step 1 merge policy:

      - list fields: union with de-duplication, nothing discarded
      - scalar fields: highest-trust source wins; ties -> most recent
        observation (we treat input order as recency since sources don't
        carry timestamps in this assessment); losing values recorded in
        provenance as alternates
      - links: same scalar-style resolution, one winner per link type

    Returns (canonical_fields: dict, provenance: list[dict]).
    """
    by_field = {}
    for obs in all_observations:
        by_field.setdefault(obs.field, []).append(obs)

    canonical = {}
    provenance = []

    # --- list fields: union + de-dup, confidence per item -----------------
    for field in ("emails", "phones"):
        seen = {}
        for obs in by_field.get(field, []):
            if obs.value is None:
                # Malformed value: keep raw in provenance, contribute nothing to the list.
                provenance.append({
                    "field": field, "source": obs.source, "method": obs.method,
                    "confidence": 0.0, "raw": obs.raw, "note": "discarded_unparseable",
                })
                continue
            if obs.value not in seen:
                seen[obs.value] = obs
                provenance.append({
                    "field": field, "source": obs.source, "method": obs.method,
                    "confidence": compute_confidence(obs), "raw": obs.raw,
                })
            else:
                # Same value confirmed by another source -> note as agreement, no duplicate entry.
                provenance.append({
                    "field": field, "source": obs.source, "method": obs.method,
                    "confidence": compute_confidence(obs), "raw": obs.raw, "note": "duplicate_confirmed",
                })
        canonical[field] = list(seen.keys())

    # skills: dedup by canonical name, merge (not sum) confidences, union sources
    skill_map = {}  # canonical name -> {"sources": set, "best_confidence": float}
    for obs in by_field.get("skills", []):
        entry = skill_map.setdefault(obs.value, {"sources": set(), "best_confidence": 0.0})
        entry["sources"].add(obs.source)
        agreement_bonus = 0.1 if len(entry["sources"]) > 1 else 0.0
        conf = compute_confidence(obs, agreement_bonus=agreement_bonus)
        entry["best_confidence"] = max(entry["best_confidence"], conf)
        provenance.append({
            "field": "skills", "source": obs.source, "method": obs.method,
            "confidence": conf, "raw": obs.raw,
        })
    canonical["skills"] = [
        {"name": name, "confidence": data["best_confidence"], "sources": sorted(data["sources"])}
        for name, data in sorted(skill_map.items())
    ]

    # experience: union all entries, flag overlaps, dedup same role across sources
    # (same company + title = same role, even if date precision differs between
    # a structured source's YYYY-MM-DD and a resume's YYYY-MM).
    experience_entries = []
    for obs in by_field.get("experience", []):
        for entry in obs.value:
            existing = next(
                (e for e in experience_entries if e["company"] == entry["company"] and e["title"] == entry["title"]),
                None,
            )
            if existing is None:
                experience_entries.append(dict(entry))
                provenance.append({
                    "field": "experience", "source": obs.source, "method": obs.method,
                    "confidence": compute_confidence(obs), "raw": f"{entry.get('company')} / {entry.get('title')}",
                })
            else:
                # Same role confirmed by another source: keep the more precise
                # (longer) date strings, but don't create a duplicate entry.
                if entry.get("start") and (not existing.get("start") or len(entry["start"]) > len(existing["start"])):
                    existing["start"] = entry["start"]
                if entry.get("end") and entry["end"] != "present" and (not existing.get("end") or len(entry["end"]) > len(existing["end"])):
                    existing["end"] = entry["end"]
                provenance.append({
                    "field": "experience", "source": obs.source, "method": obs.method,
                    "confidence": compute_confidence(obs), "raw": f"{entry.get('company')} / {entry.get('title')}",
                    "note": "duplicate_confirmed",
                })
    for entry in experience_entries:
        entry["overlapping"] = False
    for i in range(len(experience_entries)):
        for j in range(i + 1, len(experience_entries)):
            a, b = experience_entries[i], experience_entries[j]
            if a["company"] == b["company"] and a["title"] == b["title"]:
                continue  # same role across sources, not a real overlap
            if utils.date_ranges_overlap(a["start"], a["end"], b["start"], b["end"]):
                a["overlapping"] = True
                b["overlapping"] = True
    canonical["experience"] = experience_entries

    # education: union, dedup by institution+degree+field
    education_entries = []
    for obs in by_field.get("education", []):
        for entry in obs.value:
            duplicate = any(
                e["institution"] == entry["institution"] and e["degree"] == entry["degree"] and e["field"] == entry["field"]
                for e in education_entries
            )
            if not duplicate:
                education_entries.append(dict(entry))
                provenance.append({
                    "field": "education", "source": obs.source, "method": obs.method,
                    "confidence": compute_confidence(obs), "raw": entry.get("institution"),
                })
    canonical["education"] = education_entries

    # --- scalar + link fields: highest trust wins, losers recorded as alternates ---
    def resolve_scalar(field):
        candidates = by_field.get(field, [])
        if not candidates:
            return None
        # Sort by trust score descending; input order (recency) breaks ties since
        # Python's sort is stable and we iterate sources in a fixed, documented order.
        ranked = sorted(candidates, key=lambda o: o.trust_score(), reverse=True)
        winner = ranked[0]
        for obs in ranked:
            is_winner = obs is winner
            provenance.append({
                "field": field, "source": obs.source, "method": obs.method,
                "confidence": compute_confidence(obs) if is_winner else round(compute_confidence(obs) * 0.5, 3),
                "raw": obs.raw,
                "note": "winner" if is_winner else "alternate",
            })
        return winner.value

    canonical["full_name"] = resolve_scalar("full_name")
    canonical["headline"] = resolve_scalar("headline")
    canonical["years_experience"] = resolve_scalar("years_experience")

    location = {
        "city": resolve_scalar("location.city"),
        "region": resolve_scalar("location.region"),
        "country": resolve_scalar("location.country"),
    }
    canonical["location"] = location

    links = {
        "linkedin": resolve_scalar("links.linkedin"),
        "github": resolve_scalar("links.github"),
        "portfolio": resolve_scalar("links.portfolio"),
        "other": [],
    }
    canonical["links"] = links

    return canonical, provenance


# ---------------------------------------------------------------------------
# Stage: overall confidence + record assembly
# ---------------------------------------------------------------------------

def compute_overall_confidence(provenance, num_sources_attempted, num_sources_succeeded):
    """
    Single triage/sort signal. Averages the confidence of all "winning" /
    "kept" provenance entries, then scales down proportionally to how many
    of the attempted sources actually yielded data -- so a candidate with
    a missing source still gets *a* score (per "pipeline proceeds with
    reduced overall_confidence, never crashes"), just a lower one.
    """
    kept = [
        p["confidence"] for p in provenance
        if p.get("note") not in ("alternate", "discarded_unparseable")
    ]
    if not kept:
        return 0.0
    avg_confidence = sum(kept) / len(kept)
    completeness_ratio = num_sources_succeeded / num_sources_attempted if num_sources_attempted else 0.0
    return round(avg_confidence * (0.5 + 0.5 * completeness_ratio), 3)


def build_canonical_record(source_paths, skill_dictionary_path, extra_adapters=None, extra_observations=None):
    """
    Top-level pipeline entry point: detect -> parse -> extract -> normalize
    -> merge -> conflict resolution -> confidence -> provenance.

    `source_paths` is a dict like:
        {"ats_json": "...", "resume": "...", "recruiter_notes": "..."}

    `extra_adapters` is an optional dict of {source_key: adapter_fn} that
    is merged on top of the built-in adapters below, letting a caller
    (e.g. main.py) register additional source types -- such as the
    real-world PDF/DOCX/CSV/API adapters in adapters_real_world.py --
    without this module needing to import that optional file or its
    optional third-party dependencies. Every adapter, built-in or extra,
    must follow the same (path, skill_dictionary) -> list[FieldObservation]
    contract.

    `extra_observations` is an optional list[FieldObservation], already
    extracted, for sources that don't fit the "path on disk" shape (e.g.
    the LinkedIn/GitHub API adapters, which take a profile id/username
    instead of a file path). Each non-empty contribution here counts
    toward num_succeeded/num_attempted the same way a file-based source
    does, so overall_confidence still reflects how many sources actually
    yielded data.

    Returns the canonical record as a plain dict matching schemas/canonical_schema.json.
    """
    skill_dictionary = utils.load_skill_dictionary(skill_dictionary_path)

    adapters = {
        "ats_json": adapt_ats_json,
        "resume": adapt_resume_text,
        "recruiter_notes": adapt_recruiter_notes,
    }
    if extra_adapters:
        adapters.update(extra_adapters)

    all_observations = []
    num_attempted = 0
    num_succeeded = 0

    for source_key, path in source_paths.items():
        adapter = adapters.get(source_key)
        if adapter is None:
            print(f"[pipeline] No adapter registered for source '{source_key}' -- skipping")
            continue
        num_attempted += 1
        observations = adapter(path, skill_dictionary)
        if observations:
            num_succeeded += 1
        all_observations.extend(observations)

    if extra_observations:
        num_attempted += 1
        if extra_observations:
            num_succeeded += 1
        all_observations.extend(extra_observations)

    canonical_fields, provenance = merge_observations(all_observations)

    overall_confidence = compute_overall_confidence(provenance, num_attempted, num_succeeded)

    record = {
        "candidate_id": _stable_candidate_id(canonical_fields),
        "full_name": canonical_fields.get("full_name"),
        "emails": canonical_fields.get("emails", []),
        "phones": canonical_fields.get("phones", []),
        "location": canonical_fields.get("location", {"city": None, "region": None, "country": None}),
        "links": canonical_fields.get("links", {"linkedin": None, "github": None, "portfolio": None, "other": []}),
        "headline": canonical_fields.get("headline"),
        "years_experience": canonical_fields.get("years_experience"),
        "skills": canonical_fields.get("skills", []),
        "experience": canonical_fields.get("experience", []),
        "education": canonical_fields.get("education", []),
        "provenance": provenance,
        "overall_confidence": overall_confidence,
    }
    return record


def _stable_candidate_id(canonical_fields):
    """
    Deterministic candidate_id derived from the first available email, so
    repeated runs over the same inputs produce the same id (important for
    the "stable join/dedup key across runs" requirement). Falls back to a
    name-based id, then a random UUID if no identity anchor exists at all.
    """
    emails = canonical_fields.get("emails") or []
    if emails:
        seed = emails[0]
    elif canonical_fields.get("full_name"):
        seed = canonical_fields["full_name"].lower().replace(" ", "_")
    else:
        return str(uuid.uuid4())
    namespace = uuid.UUID("12345678-1234-5678-1234-567812345678")
    return str(uuid.uuid5(namespace, seed))


# ---------------------------------------------------------------------------
# Stage: runtime-configurable projection (Step 1, section 5)
# ---------------------------------------------------------------------------

def _get_nested(record, dotted_path):
    """Read a dotted path like 'location.city' out of the canonical record."""
    value = record
    for part in dotted_path.split("."):
        if isinstance(value, dict):
            value = value.get(part)
        else:
            return None
    return value


def _set_nested(target, dotted_path, value):
    parts = dotted_path.split(".")
    cursor = target
    for part in parts[:-1]:
        cursor = cursor.setdefault(part, {})
    cursor[parts[-1]] = value


def _apply_field_normalization(value, normalize_rule):
    """Apply an optional per-field normalization rule declared in the projection config."""
    if normalize_rule == "e164":
        if isinstance(value, list):
            return [
                v if (v is None or v.startswith("+")) else utils.normalize_phone_e164(v)
                for v in value
            ]
        return value
    if normalize_rule == "skill_names_only":
        if isinstance(value, list):
            return [item["name"] if isinstance(item, dict) else item for item in value]
        return value
    return value


def project_record(canonical_record, projection_config):
    """
    Apply a runtime JSON projection config to the canonical record.

    Implements: field selection, rename/remap via "from"/"to", per-field
    normalization, provenance/confidence toggling, and the on_missing
    policy (null / omit / error). The canonical record itself is never
    mutated -- this function only reads it and builds a new output dict.
    """
    on_missing = projection_config.get("on_missing", "null")
    output = {}

    for field_spec in projection_config["fields"]:
        source_path = field_spec["from"]
        target_path = field_spec["to"]
        value = _get_nested(canonical_record, source_path)

        is_missing = value is None or value == [] or value == {}
        if is_missing:
            if on_missing == "omit":
                continue
            elif on_missing == "error":
                raise ValueError(f"Required field '{source_path}' is missing for projection '{projection_config['name']}'")
            # on_missing == "null" falls through and writes None below.

        if "normalize" in field_spec and value is not None:
            value = _apply_field_normalization(value, field_spec["normalize"])

        _set_nested(output, target_path, value)

    if projection_config.get("include_confidence", True):
        output["overall_confidence"] = canonical_record.get("overall_confidence")

    if projection_config.get("include_provenance", True):
        output["provenance"] = canonical_record.get("provenance")

    return output


def build_projection_schema(projection_config):
    """
    Build a JSON Schema for the *projected* output, derived from the
    requested config (Step 1: "validated against a JSON Schema built from
    the requested config, not the internal canonical schema").

    Required-ness mirrors on_missing: fields are required unless the
    config's on_missing policy is "omit" (in which case they're optional,
    since they may legitimately be absent).
    """
    properties = {}
    required = []

    for field_spec in projection_config["fields"]:
        target_path = field_spec["to"]
        top_level_key = target_path.split(".")[0]
        # Permissive type: this is a thin generated schema whose job is to
        # catch missing/extra top-level keys post-projection, not to fully
        # re-derive nested typing (that lives in the canonical schema).
        properties[top_level_key] = {}
        if projection_config.get("on_missing") != "omit" and top_level_key not in required:
            required.append(top_level_key)

    if projection_config.get("include_confidence", True):
        properties.setdefault("overall_confidence", {"type": "number"})
        if "overall_confidence" not in required:
            required.append("overall_confidence")

    if projection_config.get("include_provenance", True):
        properties.setdefault("provenance", {"type": "array"})
        if "provenance" not in required:
            required.append("provenance")

    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": f"Projection_{projection_config['name']}",
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": True,
    }
