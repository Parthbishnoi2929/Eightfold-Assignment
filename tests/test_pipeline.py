"""
tests/test_pipeline.py

Lightweight unit tests covering the parts of the pipeline most worth
verifying explicitly: normalization edge cases, merge/conflict resolution,
the malformed-input edge cases called out in the Step 1 design, and the
projection engine. Run with:

    python -m pytest tests/ -v

or, without pytest installed:

    python tests/test_pipeline.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pipeline
import utils

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sample_inputs")
SKILL_DICT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "configs", "skill_dictionary.json")


class TestPhoneNormalization(unittest.TestCase):
    def test_plain_ten_digit_number_gets_default_country_code(self):
        self.assertEqual(utils.normalize_phone_e164("9876543210"), "+919876543210")

    def test_already_e164_passes_through(self):
        self.assertEqual(utils.normalize_phone_e164("+91 98765 43210"), "+919876543210")

    def test_separators_are_stripped(self):
        self.assertEqual(utils.normalize_phone_e164("98765-43210"), "+919876543210")

    def test_malformed_number_with_letters_returns_none(self):
        self.assertIsNone(utils.normalize_phone_e164("98-XXX-INVALID"))

    def test_empty_input_returns_none(self):
        self.assertIsNone(utils.normalize_phone_e164(""))
        self.assertIsNone(utils.normalize_phone_e164(None))

    def test_implausibly_short_number_returns_none(self):
        self.assertIsNone(utils.normalize_phone_e164("123"))


class TestDateNormalization(unittest.TestCase):
    def test_iso_date_passes_through(self):
        self.assertEqual(utils.normalize_date("2025-01-15"), "2025-01-15")

    def test_month_year_format(self):
        self.assertEqual(utils.normalize_date("Jan 2025"), "2025-01")

    def test_present_sentinel(self):
        self.assertEqual(utils.normalize_date("present"), "present")
        self.assertEqual(utils.normalize_date("Present"), "present")

    def test_unparseable_returns_none(self):
        self.assertIsNone(utils.normalize_date("sometime last year"))

    def test_overlap_detection(self):
        # Eightfold (Jan 2025 - present) and CodeLabs (May 2024 - Dec 2024) do not overlap.
        self.assertFalse(utils.date_ranges_overlap("2025-01-15", "present", "2024-05-01", "2024-12-20"))
        # Freelance (Sep 2024 - Dec 2024) and CodeLabs (May 2024 - Nov 2024) do overlap.
        self.assertTrue(utils.date_ranges_overlap("2024-09", "2024-12", "2024-05-01", "2024-11-20"))


class TestSkillNormalization(unittest.TestCase):
    def setUp(self):
        self.skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)

    def test_known_aliases_map_to_canonical_name(self):
        self.assertEqual(utils.normalize_skill_name("react.js", self.skill_dictionary), "React")
        self.assertEqual(utils.normalize_skill_name("ReactJS", self.skill_dictionary), "React")
        self.assertEqual(utils.normalize_skill_name("ML", self.skill_dictionary), "Machine Learning")
        self.assertEqual(utils.normalize_skill_name("Node JS", self.skill_dictionary), "Node.js")

    def test_unknown_skill_falls_back_to_original(self):
        self.assertEqual(utils.normalize_skill_name("Kubernetes", self.skill_dictionary), "Kubernetes")


class TestEmailAndCountryNormalization(unittest.TestCase):
    def test_email_lowercased(self):
        self.assertEqual(utils.normalize_email("Parth.Bishnoi@Example.COM"), "parth.bishnoi@example.com")

    def test_invalid_email_returns_none(self):
        self.assertIsNone(utils.normalize_email("not-an-email"))

    def test_known_country_normalizes(self):
        self.assertEqual(utils.normalize_country("india"), "India")
        self.assertEqual(utils.normalize_country("IN"), "India")

    def test_unknown_country_returns_none(self):
        self.assertIsNone(utils.normalize_country("Atlantis"))


class TestMalformedAndMissingSources(unittest.TestCase):
    """Covers the Step 1 'Edge Cases' table directly."""

    def test_missing_resume_file_returns_empty_list_not_exception(self):
        skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)
        observations = pipeline.adapt_resume_text(
            os.path.join(FIXTURES, "does_not_exist.txt"), skill_dictionary
        )
        self.assertEqual(observations, [])

    def test_corrupted_json_returns_empty_list_not_exception(self):
        skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)
        observations = pipeline.adapt_ats_json(
            os.path.join(FIXTURES, "corrupted_source.json"), skill_dictionary
        )
        self.assertEqual(observations, [])

    def test_pipeline_does_not_crash_with_only_a_corrupted_source(self):
        record = pipeline.build_canonical_record(
            {"ats_json": os.path.join(FIXTURES, "corrupted_source.json")},
            SKILL_DICT_PATH,
        )
        self.assertEqual(record["overall_confidence"], 0.0)
        self.assertEqual(record["emails"], [])
        self.assertIsNotNone(record["candidate_id"])  # still gets a stable fallback id


class TestMergeAndConflictResolution(unittest.TestCase):
    def setUp(self):
        self.record = pipeline.build_canonical_record(
            {
                "ats_json": os.path.join(FIXTURES, "ats_source.json"),
                "resume": os.path.join(FIXTURES, "resume_source.txt"),
                "recruiter_notes": os.path.join(FIXTURES, "recruiter_notes.txt"),
            },
            SKILL_DICT_PATH,
        )

    def test_emails_are_unioned_across_sources(self):
        self.assertIn("parth.bishnoi@example.com", self.record["emails"])
        self.assertIn("parthbishnoi290@gmail.com", self.record["emails"])

    def test_malformed_phone_discarded_but_not_crash(self):
        # The recruiter-notes phone is garbage; only the valid ATS/resume phone should remain.
        self.assertEqual(self.record["phones"], ["+919876543210"])

    def test_scalar_conflict_resolved_by_trust_score(self):
        # full_name appears in both ats_json (trust 0.95) and resume (trust 0.70) -> ATS wins.
        self.assertEqual(self.record["full_name"], "Parth Bishnoi")

    def test_skills_deduped_and_not_summed(self):
        skill_names = [s["name"] for s in self.record["skills"]]
        self.assertEqual(len(skill_names), len(set(skill_names)))  # no duplicates
        python_entry = next(s for s in self.record["skills"] if s["name"] == "Python")
        self.assertLessEqual(python_entry["confidence"], 1.0)  # never sums past 1.0

    def test_overlapping_experience_flagged_not_dropped(self):
        freelance = next(e for e in self.record["experience"] if e["company"] == "Freelance")
        self.assertTrue(freelance["overlapping"])
        self.assertEqual(len(self.record["experience"]), 3)  # nothing silently dropped

    def test_provenance_present_for_every_field_with_data(self):
        fields_with_provenance = {p["field"] for p in self.record["provenance"]}
        self.assertIn("emails", fields_with_provenance)
        self.assertIn("full_name", fields_with_provenance)
        self.assertIn("skills", fields_with_provenance)

    def test_candidate_id_is_deterministic_across_runs(self):
        record_again = pipeline.build_canonical_record(
            {
                "ats_json": os.path.join(FIXTURES, "ats_source.json"),
                "resume": os.path.join(FIXTURES, "resume_source.txt"),
                "recruiter_notes": os.path.join(FIXTURES, "recruiter_notes.txt"),
            },
            SKILL_DICT_PATH,
        )
        self.assertEqual(self.record["candidate_id"], record_again["candidate_id"])


class TestProjection(unittest.TestCase):
    def setUp(self):
        self.record = pipeline.build_canonical_record(
            {
                "ats_json": os.path.join(FIXTURES, "ats_source.json"),
                "resume": os.path.join(FIXTURES, "resume_source.txt"),
            },
            SKILL_DICT_PATH,
        )

    def test_default_projection_includes_provenance(self):
        config = {
            "name": "default", "on_missing": "null", "include_provenance": True,
            "include_confidence": True,
            "fields": [{"from": "full_name", "to": "full_name"}],
        }
        result = pipeline.project_record(self.record, config)
        self.assertIn("provenance", result)
        self.assertIn("overall_confidence", result)

    def test_custom_projection_renames_and_omits(self):
        config = {
            "name": "custom", "on_missing": "omit", "include_provenance": False,
            "include_confidence": False,
            "fields": [
                {"from": "full_name", "to": "name"},
                {"from": "links.portfolio", "to": "site"},
            ],
        }
        # links.portfolio is present in the resume source, so it should appear.
        result = pipeline.project_record(self.record, config)
        self.assertIn("name", result)
        self.assertNotIn("provenance", result)
        self.assertNotIn("overall_confidence", result)

    def test_on_missing_error_raises_for_missing_field(self):
        config = {
            "name": "strict", "on_missing": "error", "include_provenance": False,
            "include_confidence": False,
            "fields": [{"from": "links.github", "to": "github"}],
        }
        # Build a record with no github link at all.
        bare_record = pipeline.build_canonical_record(
            {"ats_json": os.path.join(FIXTURES, "ats_source.json")}, SKILL_DICT_PATH
        )
        with self.assertRaises(ValueError):
            pipeline.project_record(bare_record, config)

    def test_generated_projection_schema_has_unique_required_fields(self):
        config = {
            "name": "default", "on_missing": "null", "include_provenance": True,
            "include_confidence": True,
            "fields": [
                {"from": "full_name", "to": "full_name"},
                {"from": "overall_confidence", "to": "overall_confidence"},
            ],
        }
        schema = pipeline.build_projection_schema(config)
        self.assertEqual(len(schema["required"]), len(set(schema["required"])))


if __name__ == "__main__":
    unittest.main(verbosity=2)
