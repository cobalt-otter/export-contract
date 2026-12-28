"""JUnit XML report format tests (exit codes and XML safety)."""

import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from export_contract import render_junit

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class JUnitFormatTests(unittest.TestCase):
    def run_cli(self, csv_name, json_name="normal.json"):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "export_contract.py"),
             "--manifest", str(EXAMPLES / "expectation.json"),
             "--csv", str(EXAMPLES / csv_name), "--json", str(EXAMPLES / json_name),
             "--format", "junit"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )

    def test_pass_exit_zero_and_clean_testsuite(self):
        result = self.run_cli("normal.csv")
        self.assertEqual(result.returncode, 0, result.stderr)
        root = ET.fromstring(result.stdout)
        self.assertEqual((root.get("tests"), root.get("failures"), root.get("errors")), ("1", "0", "0"))
        self.assertEqual(len(root.findall(".//failure")), 0)

    def test_fail_invalid_and_unverified_keep_exit_codes_and_flag_failure(self):
        cases = [
            ("changed-value.csv", "normal.json", 1),
            ("normal.csv", "unavailable-verdict.json", 3),
            ("normal.csv", "malformed.json", 2),
        ]
        for csv_name, json_name, expected_exit in cases:
            with self.subTest(json=json_name):
                result = self.run_cli(csv_name, json_name)
                self.assertEqual(result.returncode, expected_exit, result.stderr)
                root = ET.fromstring(result.stdout)
                self.assertGreater(int(root.get("failures")), 0)
                self.assertGreater(len(root.findall(".//failure")), 0)

    def test_junit_strips_illegal_xml_chars_and_preserves_unicode(self):
        report = {
            "status": "fail",
            "issues": [{"file": "导出.csv", "field": "w", "code": "value_mismatch",
                        "message": "bad <tag> & \"x\" \x00\x01 中文", "key": "01"}],
        }
        text = render_junit(report)
        text.encode("ascii")  # must never fail under ASCII redirect
        self.assertNotIn("\x00", text)
        root = ET.fromstring(text)
        failure = root.find(".//failure")
        self.assertIn("中文", failure.get("message"))
        self.assertIn("<tag>", failure.text)
        self.assertNotIn("\x01", failure.text)


if __name__ == "__main__":
    unittest.main()
