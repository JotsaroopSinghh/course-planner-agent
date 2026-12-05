import json
import re
import unittest
from datetime import date

from app.agent import _run_tool_call
from app.graph import DEFAULT_DATASET_PATH, collect_course_codes, load_courses, requirement_status, satisfies
from app.planner import plan_to_course
from app.profile import StudentProfile


def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError(f"duplicate JSON field: {key}")
        fields[key] = value
    return fields


class CatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.courses = load_courses()

    def test_release_has_original_courses_and_dependency_records(self):
        original = load_courses(DEFAULT_DATASET_PATH.with_name("ualberta_cmput.json"))
        self.assertTrue(original.keys() <= self.courses.keys())
        self.assertGreaterEqual(len(self.courses), 60)
        for code in ("ENCMP 100", "CMPUT 101", "MATH 125", "STAT 151", "ECE 212"):
            self.assertIn(code, self.courses)

    def test_source_identity_and_rule_evidence(self):
        with DEFAULT_DATASET_PATH.open() as source:
            records = json.load(source, object_pairs_hook=unique_fields)
        for code, record in records.items():
            with self.subTest(course=code):
                subject, number = code.rsplit(" ", 1)
                suffix = subject.lower().replace(" ", "") + "/" + number
                self.assertEqual(record["source"], "https://apps.ualberta.ca/catalogue/course/" + suffix)
                self.assertTrue(record["title"].strip())
                self.assertGreater(record["units"], 0)
                date.fromisoformat(record["source_checked"])
                for field in ("prereqs", "coreqs"):
                    self.assertIn(field, record)
                    self.assertEqual(bool(record["source_rules"][field]), record[field] != {"and": []})

    def test_cmput_379_requires_one_choice_from_each_group(self):
        # Official CMPUT 379 lists (201 and 204, or 275) plus a systems course.
        for completed, expected in [
            ({"CMPUT 275", "ECE 212"}, True),
            ({"CMPUT 201", "CMPUT 204", "CMPUT 229"}, True),
            ({"CMPUT 201", "ECE 212"}, False),
            ({"CMPUT 204", "ECE 212"}, False),
            ({"CMPUT 275"}, False),
        ]:
            with self.subTest(completed=completed):
                status = requirement_status("CMPUT 379", completed, set(), self.courses)
                self.assertEqual(status["eligible"], expected)

    def test_rule_leaves_and_simple_choices_match_the_frozen_source_clauses(self):
        subjects = r"CMPUT|MATHEMATICS|MATH|STAT|SCI|ECE|E E|ENCMP"
        token = re.compile(rf"\b(?:({subjects})\s+)?(\d+(?:-\d+)?)\b")
        for code, record in self.courses.items():
            for field, clause in record["source_rules"].items():
                with self.subTest(course=code, field=field):
                    rule = record[field]
                    text = (clause or "").partition(":")[2].upper()
                    references = set()
                    subject = None
                    for label, number in token.findall(text):
                        if label:
                            subject = "MATH" if label == "MATHEMATICS" else label
                        self.assertIsNotNone(subject)
                        references.add(f"{subject} {number}")
                    self.assertEqual(collect_course_codes(rule), references)
                    if len(references) < 2 or ";" in text:
                        continue
                    conjunction = " AND " in text
                    disjunction = " OR " in text
                    if conjunction != disjunction:
                        for course in references:
                            self.assertEqual(satisfies(rule, {course}), disjunction)
                            self.assertEqual(satisfies(rule, references - {course}), disjunction)

    def test_optional_cycle_has_an_alternative_in_the_published_data(self):
        plan = plan_to_course("ECE 212", StudentProfile.from_dict({
            "completed_courses": ["ECE 210"],
        }), self.courses)
        self.assertEqual(plan["prerequisite_plan"], [])

    def test_math_102_prerequisite_or_corequisite_accepts_current_math_100(self):
        result = requirement_status("MATH 102", set(), {"MATH 100"}, self.courses)
        self.assertTrue(result["eligible"])
        self.assertIn("Restricted to Engineering students.", " ".join(result["catalogue_notes"]))

    def test_statistics_235_keeps_fractional_units_and_separate_corequisite(self):
        course = self.courses["STAT 235"]
        self.assertEqual(course["units"], 3.8)
        self.assertEqual(course["prereqs"], "MATH 100")
        self.assertEqual(course["coreqs"], "MATH 101")
        for completed, current, expected in [
            ({"MATH 100"}, {"MATH 101"}, True),
            ({"MATH 101"}, {"MATH 100"}, False),
            ({"MATH 100"}, set(), False),
        ]:
            self.assertEqual(requirement_status("STAT 235", completed, current, self.courses)["eligible"], expected)

    def test_credit_exclusions_are_visible_to_the_agent(self):
        result = _run_tool_call("get_course_requirements", {"course_code": "CMPUT 174"},
                                StudentProfile(), self.courses, {})
        notes = " ".join(result["catalogue_notes"])
        self.assertIn("CMPUT 274", notes)
        self.assertIn("ENCMP 100", notes)
        self.assertEqual(result["prerequisites"], {"or": ["MATH 30", "MATH 30-1", "MATH 30-2"]})

    def test_math_125_and_cmput_291_metadata(self):
        self.assertEqual(self.courses["MATH 125"]["prereqs"], "MATH 30-1")
        self.assertTrue(any("programming experience" in note.lower()
                            for note in self.courses["CMPUT 291"]["catalogue_notes"]))
