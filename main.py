"""
main.py

CLI entry point for the candidate profile transformation pipeline.

Core usage (assessment scope -- structured JSON + unstructured text):
    python main.py \
        --ats sample_inputs/ats_source.json \
        --resume sample_inputs/resume_source.txt \
        --recruiter-notes sample_inputs/recruiter_notes.txt \
        --config configs/default_config.json \
        --out outputs/output_default.json

Real-world extended sources (optional, requires requirements-extended.txt):
    python main.py \
        --resume-pdf path/to/resume.pdf \
        --resume-docx path/to/resume.docx \
        --ats-csv path/to/ats_export.csv \
        --github-username someuser \
        --linkedin-id someprofile --linkedin-token $LINKEDIN_ACCESS_TOKEN \
        --config configs/default_config.json \
        --out outputs/output_real_world.json

All source flags (core and extended) are independently optional and can be
freely mixed in a single run -- the merge/conflict/confidence logic treats
every source identically regardless of which adapter produced it.

Run `python main.py --help` for all options.
"""

import argparse
import json
import os
import sys

import pipeline
import utils

DEFAULT_SKILL_DICTIONARY = "configs/skill_dictionary.json"
DEFAULT_CANONICAL_SCHEMA = "schemas/canonical_schema.json"


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run the candidate profile transformation pipeline end-to-end."
    )
    parser.add_argument("--ats", help="Path to the structured ATS JSON source.")
    parser.add_argument("--resume", help="Path to the unstructured resume text source.")
    parser.add_argument("--recruiter-notes", help="Path to the unstructured recruiter notes source.")

    # --- Real-world extended sources (optional; see requirements-extended.txt) ---
    parser.add_argument("--resume-pdf", help="[Extended] Path to a PDF resume (requires pdfplumber).")
    parser.add_argument("--resume-docx", help="[Extended] Path to a DOCX resume (requires python-docx).")
    parser.add_argument("--ats-csv", help="[Extended] Path to a real ATS CSV export (e.g. Greenhouse/Lever).")
    parser.add_argument("--github-username", help="[Extended] GitHub username to pull profile + inferred skills from (requires requests).")
    parser.add_argument("--github-token", default=None, help="[Extended] Optional GitHub personal access token, to raise the API rate limit.")
    parser.add_argument("--linkedin-id", help="[Extended] LinkedIn profile identifier (requires --linkedin-token and requests).")
    parser.add_argument("--linkedin-token", default=None, help="[Extended] OAuth access token for the LinkedIn API (caller must already hold this).")

    parser.add_argument(
        "--config",
        default="configs/default_config.json",
        help="Path to the runtime projection config JSON (default: configs/default_config.json).",
    )
    parser.add_argument(
        "--skill-dictionary",
        default=DEFAULT_SKILL_DICTIONARY,
        help="Path to the canonical skill-name dictionary JSON.",
    )
    parser.add_argument(
        "--out",
        default="outputs/output.json",
        help="Path to write the final projected, validated JSON output.",
    )
    parser.add_argument(
        "--canonical-out",
        default=None,
        help="Optional path to also dump the raw (pre-projection) canonical record, for debugging.",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    source_paths = {}
    if args.ats:
        source_paths["ats_json"] = args.ats
    if args.resume:
        source_paths["resume"] = args.resume
    if args.recruiter_notes:
        source_paths["recruiter_notes"] = args.recruiter_notes

    extra_adapters = {}
    extra_observations = []

    uses_extended_sources = any([
        args.resume_pdf, args.resume_docx, args.ats_csv, args.github_username, args.linkedin_id,
    ])
    if uses_extended_sources:
        # Imported lazily so the core assessment-scope pipeline never requires
        # this optional module (or its optional third-party dependencies)
        # unless an extended source flag is actually used.
        try:
            import adapters_real_world
        except ImportError as exc:
            print(f"Error: could not load adapters_real_world.py: {exc}", file=sys.stderr)
            sys.exit(1)

        skill_dictionary_for_extras = utils.load_skill_dictionary(args.skill_dictionary)

        if args.resume_pdf:
            source_paths["resume_pdf"] = args.resume_pdf
            extra_adapters["resume_pdf"] = adapters_real_world.adapt_resume_pdf
        if args.resume_docx:
            source_paths["resume_docx"] = args.resume_docx
            extra_adapters["resume_docx"] = adapters_real_world.adapt_resume_docx
        if args.ats_csv:
            source_paths["ats_csv"] = args.ats_csv
            extra_adapters["ats_csv"] = adapters_real_world.adapt_ats_csv
        if args.github_username:
            extra_observations.extend(adapters_real_world.adapt_github_api(
                args.github_username, skill_dictionary_for_extras, access_token=args.github_token,
            ))
        if args.linkedin_id:
            extra_observations.extend(adapters_real_world.adapt_linkedin_api(
                args.linkedin_id, args.linkedin_token, skill_dictionary_for_extras,
            ))

    if not source_paths and not extra_observations:
        print(
            "Error: at least one source must be provided "
            "(--ats, --resume, --recruiter-notes, or an extended source flag -- see --help).",
            file=sys.stderr,
        )
        sys.exit(1)

    if not os.path.exists(args.skill_dictionary):
        print(f"Error: skill dictionary not found at {args.skill_dictionary}", file=sys.stderr)
        sys.exit(1)

    # --- Stage 1-9: detect/parse/extract/normalize/merge/conflict/confidence/provenance ---
    print(f"[main] Building canonical record from sources: {list(source_paths.keys())}"
          f"{' + linkedin_api' if args.linkedin_id else ''}"
          f"{' + github_api' if args.github_username else ''}")
    canonical_record = pipeline.build_canonical_record(
        source_paths, args.skill_dictionary,
        extra_adapters=extra_adapters or None,
        extra_observations=extra_observations or None,
    )

    if args.canonical_out:
        os.makedirs(os.path.dirname(args.canonical_out) or ".", exist_ok=True)
        with open(args.canonical_out, "w", encoding="utf-8") as f:
            json.dump(canonical_record, f, indent=2)
        print(f"[main] Canonical record written to {args.canonical_out}")

    # Sanity-check the canonical record itself before projecting, so a bug in
    # extraction/merge is caught early rather than surfacing only as a
    # confusing projection-schema failure downstream.
    if os.path.exists(DEFAULT_CANONICAL_SCHEMA):
        canonical_schema, schema_err = utils.load_json_file(DEFAULT_CANONICAL_SCHEMA)
        if schema_err:
            print(f"[main] Warning: could not load canonical schema: {schema_err}", file=sys.stderr)
        else:
            is_valid, error = utils.validate_against_schema(canonical_record, canonical_schema)
            if not is_valid:
                print(f"[main] Error: canonical record failed schema validation: {error}", file=sys.stderr)
                sys.exit(1)
            print("[main] Canonical record passed schema validation.")

    # --- Stage 10: runtime-configurable projection ---
    projection_config, config_err = utils.load_json_file(args.config)
    if config_err:
        print(f"[main] Error loading projection config: {config_err}", file=sys.stderr)
        sys.exit(1)

    required_keys = {"name", "fields", "on_missing"}
    missing_keys = required_keys - projection_config.keys()
    if missing_keys:
        print(f"[main] Error: projection config is missing required keys: {missing_keys}", file=sys.stderr)
        sys.exit(1)

    # Fail fast on a config that references an unknown canonical path
    # (Step 1: "fails validation at config-load time, not silently at runtime").
    valid_top_level_paths = {
        "candidate_id", "full_name", "emails", "phones", "location", "links",
        "headline", "years_experience", "skills", "experience", "education",
        "overall_confidence", "provenance",
    }
    for field_spec in projection_config["fields"]:
        root = field_spec["from"].split(".")[0]
        if root not in valid_top_level_paths:
            print(
                f"[main] Error: projection config references unknown canonical path "
                f"'{field_spec['from']}'",
                file=sys.stderr,
            )
            sys.exit(1)

    try:
        projected_output = pipeline.project_record(canonical_record, projection_config)
    except ValueError as exc:
        print(f"[main] Error during projection: {exc}", file=sys.stderr)
        sys.exit(1)

    # --- Stage 11: schema validation against a schema built from the config ---
    projection_schema = pipeline.build_projection_schema(projection_config)
    is_valid, error = utils.validate_against_schema(projected_output, projection_schema)
    if not is_valid:
        print(f"[main] Error: projected output failed schema validation: {error}", file=sys.stderr)
        sys.exit(1)
    print(f"[main] Projected output ('{projection_config['name']}') passed schema validation.")

    # --- Stage 12: final output ---
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(projected_output, f, indent=2)
    print(f"[main] Final output written to {args.out}")


if __name__ == "__main__":
    main()
