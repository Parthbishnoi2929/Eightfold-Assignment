"""
tests/test_adapters_real_world.py

Tests for the optional real-world adapters (PDF, DOCX, CSV, LinkedIn/GitHub
API). Kept in a separate file from tests/test_pipeline.py so the core
assessment test suite has zero dependency on pdfplumber/python-docx/requests.

Skips automatically if the optional dependencies aren't installed, so
`pytest tests/` still passes cleanly in a core-only environment.

Run with:
    pip install -r requirements.txt -r requirements-extended.txt
    python -m pytest tests/test_adapters_real_world.py -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pipeline  # noqa: E402
import utils  # noqa: E402

EXTENDED_FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sample_inputs_extended")
SKILL_DICT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "configs", "skill_dictionary.json")

try:
    import adapters_real_world as arw
    EXTENDED_ADAPTERS_IMPORTABLE = True
except ImportError:
    EXTENDED_ADAPTERS_IMPORTABLE = False

try:
    import pdfplumber  # noqa: F401
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

try:
    import docx  # noqa: F401
    HAS_PYTHON_DOCX = True
except ImportError:
    HAS_PYTHON_DOCX = False


@unittest.skipUnless(EXTENDED_ADAPTERS_IMPORTABLE, "adapters_real_world.py not importable")
class TestAtsCsvAdapter(unittest.TestCase):
    """The CSV adapter has no optional third-party dependency, so it always runs."""

    def setUp(self):
        self.skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)
        self.csv_path = os.path.join(EXTENDED_FIXTURES, "ats_export.csv")

    def test_extracts_core_fields(self):
        observations = arw.adapt_ats_csv(self.csv_path, self.skill_dictionary)
        by_field = {}
        for obs in observations:
            by_field.setdefault(obs.field, []).append(obs.value)
        self.assertIn("Parth Bishnoi", by_field.get("full_name", []))
        self.assertIn("parth.bishnoi@example.com", by_field.get("emails", []))
        self.assertIn("+919876543210", by_field.get("phones", []))

    def test_skills_are_canonicalized(self):
        observations = arw.adapt_ats_csv(self.csv_path, self.skill_dictionary)
        skill_values = [obs.value for obs in observations if obs.field == "skills"]
        self.assertIn("React", skill_values)  # "react.js" -> "React" via skill_dictionary.json

    def test_missing_file_returns_empty_list(self):
        observations = arw.adapt_ats_csv(
            os.path.join(EXTENDED_FIXTURES, "does_not_exist.csv"), self.skill_dictionary
        )
        self.assertEqual(observations, [])

    def test_malformed_csv_degrades_gracefully(self):
        bad_path = os.path.join(EXTENDED_FIXTURES, "_malformed_test.csv")
        with open(bad_path, "wb") as f:
            f.write(b"\xff\xfe not valid utf-8 csv content")
        try:
            observations = arw.adapt_ats_csv(bad_path, self.skill_dictionary)
            self.assertEqual(observations, [])
        finally:
            os.remove(bad_path)

    def test_feeds_into_full_pipeline_via_extra_adapters(self):
        record = pipeline.build_canonical_record(
            {"ats_csv": self.csv_path},
            SKILL_DICT_PATH,
            extra_adapters={"ats_csv": arw.adapt_ats_csv},
        )
        self.assertEqual(record["full_name"], "Parth Bishnoi")
        self.assertGreater(record["overall_confidence"], 0.0)


@unittest.skipUnless(EXTENDED_ADAPTERS_IMPORTABLE and HAS_PDFPLUMBER, "pdfplumber not installed")
class TestResumePdfAdapter(unittest.TestCase):
    def setUp(self):
        self.skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)

    def test_missing_file_returns_empty_list(self):
        observations = arw.adapt_resume_pdf(
            os.path.join(EXTENDED_FIXTURES, "does_not_exist.pdf"), self.skill_dictionary
        )
        self.assertEqual(observations, [])

    def test_extracts_fields_from_sample_pdf(self):
        pdf_path = os.path.join(EXTENDED_FIXTURES, "resume_source.pdf")
        if not os.path.exists(pdf_path):
            self.skipTest("sample resume_source.pdf not present")
        observations = arw.adapt_resume_pdf(pdf_path, self.skill_dictionary)
        emails = [obs.value for obs in observations if obs.field == "emails"]
        self.assertIn("parth.bishnoi@example.com", emails)
        self.assertTrue(all(obs.source == "resume_pdf" for obs in observations))


@unittest.skipUnless(EXTENDED_ADAPTERS_IMPORTABLE and HAS_PYTHON_DOCX, "python-docx not installed")
class TestResumeDocxAdapter(unittest.TestCase):
    def setUp(self):
        self.skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)

    def test_missing_file_returns_empty_list(self):
        observations = arw.adapt_resume_docx(
            os.path.join(EXTENDED_FIXTURES, "does_not_exist.docx"), self.skill_dictionary
        )
        self.assertEqual(observations, [])

    def test_extracts_fields_from_sample_docx(self):
        docx_path = os.path.join(EXTENDED_FIXTURES, "resume_source.docx")
        if not os.path.exists(docx_path):
            self.skipTest("sample resume_source.docx not present")
        observations = arw.adapt_resume_docx(docx_path, self.skill_dictionary)
        emails = [obs.value for obs in observations if obs.field == "emails"]
        self.assertIn("parth.bishnoi@example.com", emails)
        self.assertTrue(all(obs.source == "resume_docx" for obs in observations))


@unittest.skipUnless(EXTENDED_ADAPTERS_IMPORTABLE, "adapters_real_world.py not importable")
class TestLinkedinApiAdapterGracefulDegradation(unittest.TestCase):
    """
    These tests only check graceful-degradation behavior (no token, no
    network) -- they deliberately do not hit the real LinkedIn API, since
    that requires a partner OAuth app and member consent that can't be
    faked in a test environment.
    """

    def test_no_token_returns_empty_list_without_crashing(self):
        skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)
        observations = arw.adapt_linkedin_api("someprofile", None, skill_dictionary)
        self.assertEqual(observations, [])


@unittest.skipUnless(EXTENDED_ADAPTERS_IMPORTABLE, "adapters_real_world.py not importable")
class TestGithubApiAdapterGracefulDegradation(unittest.TestCase):
    """
    Only checks that a network/auth failure degrades to [] instead of
    raising -- does not assert on real API response content, since that
    would make the test suite dependent on network access and a specific
    GitHub account's live data.
    """

    def test_nonexistent_user_returns_empty_list_without_crashing(self):
        skill_dictionary = utils.load_skill_dictionary(SKILL_DICT_PATH)
        # A username this unlikely to exist will 404; if network access is
        # unavailable in the test environment, the request itself fails --
        # either way, the adapter must degrade to [] rather than raise.
        observations = arw.adapt_github_api(
            "this-user-almost-certainly-does-not-exist-zzz999", skill_dictionary
        )
        self.assertEqual(observations, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
