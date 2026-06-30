"""
utils.py

Stateless helper functions used by the pipeline: normalization (phones, dates,
skills), JSON Schema validation, and small parsing utilities for the
unstructured text sources. No I/O orchestration lives here -- only pure
functions that are easy to unit test in isolation.
"""

import json
import re
from datetime import datetime

import jsonschema

# ---------------------------------------------------------------------------
# Skill normalization
# ---------------------------------------------------------------------------


def load_skill_dictionary(path):
    """Load the canonical skill-name lookup table (lowercased key -> display name)."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def normalize_skill_name(raw_skill, skill_dictionary):
    """
    Map a raw skill string to its canonical display name.

    Falls back to a simple title-cased version of the raw string if no
    dictionary entry exists, so unknown skills are still usable rather than
    dropped (matches the "collapse via canonical skill dictionary" rule from
    the Step 1 design, while staying graceful for unmapped values).
    """
    key = raw_skill.strip().lower()
    if key in skill_dictionary:
        return skill_dictionary[key]
    return raw_skill.strip()


# ---------------------------------------------------------------------------
# Phone normalization (E.164)
# ---------------------------------------------------------------------------

# Default country calling code used when a local-format number has no
# explicit country code. India (+91) is used because all sample inputs are
# India-based; in a production system this would come from candidate
# location context instead of being hardcoded.
DEFAULT_COUNTRY_CODE = "91"


def normalize_phone_e164(raw_phone):
    """
    Normalize a raw phone string to E.164 format (e.g. +919876543210).

    Returns None if the input cannot be confidently normalized (e.g. it
    contains letters or has an implausible digit count). The caller is
    responsible for preserving the original raw string in provenance, per
    the Step 1 edge-case policy: "Malformed / unparseable phone number ->
    discarded to null in output; raw value preserved in provenance.raw".
    """
    if not raw_phone:
        return None

    digits = re.sub(r"[^\d+]", "", raw_phone)

    # Reject anything that still contains non-digit characters after
    # stripping common separators (catches placeholders like "98-XXX-INVALID").
    if not re.fullmatch(r"\+?\d+", digits):
        return None

    has_plus = digits.startswith("+")
    digits_only = digits.lstrip("+")

    if has_plus:
        national_number = digits_only
    elif len(digits_only) == 10:
        # Bare 10-digit local number -> assume default country code.
        national_number = DEFAULT_COUNTRY_CODE + digits_only
    elif digits_only.startswith("0") and len(digits_only) == 11:
        # Leading trunk "0" prefix -> strip it, assume default country code.
        national_number = DEFAULT_COUNTRY_CODE + digits_only[1:]
    else:
        national_number = digits_only

    # E.164 numbers are 8-15 digits total (excluding the leading '+').
    if not (8 <= len(national_number) <= 15):
        return None

    return "+" + national_number


# ---------------------------------------------------------------------------
# Date normalization
# ---------------------------------------------------------------------------

_MONTH_NAMES = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}


def normalize_date(raw_date):
    """
    Normalize a raw date string to ISO 8601 (YYYY-MM-DD or YYYY-MM).

    Handles three shapes seen across the sample sources:
      - "2025-01-15"        (already ISO)
      - "Jan 2025"          (month name + year, no day)
      - "present" / "current" -> returned unchanged (sentinel, not a date)

    Returns None for anything unparseable, so callers can degrade
    gracefully rather than crash on an unexpected format.
    """
    if not raw_date:
        return None

    text = raw_date.strip()
    lowered = text.lower()

    if lowered in ("present", "current", "ongoing", "now"):
        return "present"

    # Already ISO (YYYY-MM-DD or YYYY-MM).
    if re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", text):
        return text

    # "Jan 2025" / "January 2025"
    match = re.fullmatch(r"([A-Za-z]{3,9})\s+(\d{4})", text)
    if match:
        month_token = match.group(1)[:3].lower()
        year = match.group(2)
        month = _MONTH_NAMES.get(month_token)
        if month:
            return f"{year}-{month}"

    # Fallback: try a few common explicit formats.
    for fmt in ("%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue

    return None


def date_to_sort_key(normalized_date):
    """Convert a normalized date (or 'present') to a sortable tuple for overlap checks."""
    if normalized_date is None:
        return (0, 0, 0)
    if normalized_date == "present":
        return (9999, 12, 31)
    parts = normalized_date.split("-")
    year = int(parts[0])
    month = int(parts[1]) if len(parts) > 1 else 1
    day = int(parts[2]) if len(parts) > 2 else 1
    return (year, month, day)


def date_ranges_overlap(start_a, end_a, start_b, end_b):
    """Return True if two [start, end] date ranges overlap (inclusive)."""
    a_start, a_end = date_to_sort_key(start_a), date_to_sort_key(end_a)
    b_start, b_end = date_to_sort_key(start_b), date_to_sort_key(end_b)
    return a_start <= b_end and b_start <= a_end


# ---------------------------------------------------------------------------
# Email normalization
# ---------------------------------------------------------------------------

def normalize_email(raw_email):
    """Lowercase and strip whitespace; return None if it doesn't look like an email."""
    if not raw_email:
        return None
    candidate = raw_email.strip().lower()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", candidate):
        return candidate
    return None


# ---------------------------------------------------------------------------
# Country normalization
# ---------------------------------------------------------------------------

_KNOWN_COUNTRIES = {
    "india": "India",
    "in": "India",
    "united states": "United States",
    "usa": "United States",
    "us": "United States",
}


def normalize_country(raw_country):
    """
    Map a raw country string to a known canonical form.

    Per Step 1 edge case "Unknown / unmapped country string -> field set to
    null; original string retained in provenance for manual review", unknown
    values resolve to None rather than being passed through unchanged.
    """
    if not raw_country:
        return None
    key = raw_country.strip().lower()
    return _KNOWN_COUNTRIES.get(key)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def validate_against_schema(instance, schema):
    """
    Validate `instance` against a JSON Schema dict.

    Returns (is_valid, error_message). Never raises -- validation failure is
    a normal, expected outcome the caller should be able to inspect and log.
    """
    try:
        jsonschema.validate(instance=instance, schema=schema)
        return True, None
    except jsonschema.exceptions.ValidationError as exc:
        return False, exc.message
    except jsonschema.exceptions.SchemaError as exc:
        return False, f"Invalid schema: {exc.message}"


def load_json_file(path):
    """
    Load a JSON file, returning (data, error). Never raises.

    On a missing file or malformed JSON, returns (None, error_message) so
    adapters can implement the "return empty result set rather than
    raising" rule from the Step 1 validation strategy.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, f"File not found: {path}"
    except json.JSONDecodeError as exc:
        return None, f"Malformed JSON in {path}: {exc.msg} (line {exc.lineno})"
