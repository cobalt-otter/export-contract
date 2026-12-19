"""Exercise the public ExportContract command against synthetic input files."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "export_contract.py"
EXAMPLES = Path("examples")
EXPECTATION = EXAMPLES / "expectation.json"
NORMAL_CSV = EXAMPLES / "normal.csv"
NORMAL_JSON = EXAMPLES / "normal.json"


def run_cli(*args, env=None):
    return subprocess.run(
        [sys.executable, "-B", str(CLI), *(str(arg) for arg in args)],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        env=env,
    )


class ExportContractCLI(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="export-contract-test-")
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)

    def variant(self, name, text):
        path = self.scratch / name
        path.write_bytes(text.encode("utf-8"))
        return path

    def fixture_text(self, path):
        return (ROOT / path).read_text(encoding="utf-8")

    def fixture_json(self, path):
        return json.loads(self.fixture_text(path))

    def variant_json(self, name, document):
        return self.variant(name, json.dumps(document) + "\n")

    def check(self, code, status, *, manifest=EXPECTATION, csv=NORMAL_CSV,
              json_export=NORMAL_JSON):
        result = run_cli("--manifest", manifest, "--csv", csv, "--json",
                         json_export, "--format", "json")
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], status, report)
        self.assertIsInstance(report["issues"], list)
        return report

    def assert_issue(self, report, path, field=None):
        self.assertTrue(
            any(
                issue["file"] == str(path)
                and (field is None or issue["field"] == field)
                for issue in report["issues"]
            ),
            (str(path), field, report),
        )

    def test_normal_example_passes_and_confirms_verdict(self):
        report = self.check(0, "pass")
        self.assertEqual(report["verdict_agreement"], "verified")
        self.assertEqual(report["issues"], [])

    def test_public_mutations_identify_file_and_field(self):
        cases = (
            ("changed-value.csv", 1, "fail", "value", "verified"),
            ("stripped-code.csv", 1, "fail", "code", "verified"),
            ("wrong-verdict.json", 1, "fail", "verdict", "mismatch"),
            ("malformed.json", 2, "invalid", None, None),
            ("unavailable-verdict.json", 3, "unverified", "verdict", "unverified"),
        )
        for filename, code, status, field, agreement in cases:
            with self.subTest(filename=filename):
                changed = EXAMPLES / filename
                if changed.suffix == ".csv":
                    report = self.check(code, status, csv=changed)
                else:
                    report = self.check(code, status, json_export=changed)
                self.assert_issue(report, changed, field)
                if agreement is not None:
                    self.assertEqual(report["verdict_agreement"], agreement)

    def test_matching_wrong_values_fail_against_independent_manifest(self):
        csv = EXAMPLES / "changed-value.csv"
        document = self.fixture_json(NORMAL_JSON)
        document["report"]["rows"][0]["reading"]["value"] = "12.31"
        json_export = self.variant_json("changed report.json", document)
        report = self.check(1, "fail", csv=csv, json_export=json_export)
        self.assert_issue(report, csv, "value")
        self.assert_issue(report, json_export, "value")

    def test_identical_wrong_verdicts_fail_against_independent_manifest(self):
        csv = self.variant("wrong.csv", self.fixture_text(NORMAL_CSV).replace(
            ",PASS", ",FAIL"
        ))
        json_export = EXAMPLES / "wrong-verdict.json"
        report = self.check(1, "fail", csv=csv, json_export=json_export)
        self.assertEqual(report["verdict_agreement"], "mismatch")
        self.assert_issue(report, csv, "verdict")
        self.assert_issue(report, json_export, "verdict")

    def test_json_numeric_code_does_not_match_text_code(self):
        document = self.fixture_json(NORMAL_JSON)
        document["report"]["rows"][1]["code"] = 1
        json_export = self.variant_json("numeric-code.json", document)
        report = self.check(1, "fail", json_export=json_export)
        self.assert_issue(report, json_export, "code")

    def test_different_key_with_identical_count_fails(self):
        document = self.fixture_json(NORMAL_JSON)
        document["report"]["rows"][0]["code"] = "02"
        json_export = self.variant_json("unexpected-key.json", document)
        report = self.check(1, "fail", json_export=json_export)
        self.assert_issue(report, json_export, "code")

    def test_nonblank_key_whitespace_is_significant(self):
        manifest = self.fixture_json(EXPECTATION)
        manifest["rows"][0]["code"] = " 01 "
        expectation = self.variant_json("spaced-expectation.json", manifest)
        csv = self.variant(
            "spaced-key.csv", self.fixture_text(NORMAL_CSV).replace("01,12.30", " 01 ,12.30")
        )
        document = self.fixture_json(NORMAL_JSON)
        document["report"]["rows"][0]["code"] = " 01 "
        json_export = self.variant_json("spaced-key.json", document)
        self.check(0, "pass", manifest=expectation, csv=csv, json_export=json_export)

        report = self.check(1, "fail", manifest=expectation, csv=csv)
        self.assert_issue(report, NORMAL_JSON, "code")

    def test_blank_or_whitespace_only_manifest_key_is_invalid(self):
        for value in ("", " \t"):
            with self.subTest(value=value):
                manifest = self.fixture_json(EXPECTATION)
                manifest["rows"][0]["code"] = value
                expectation = self.variant_json("blank-key-expectation.json", manifest)
                report = self.check(2, "invalid", manifest=expectation)
                self.assert_issue(report, expectation, "code")

    def test_fewer_rows_fail_even_when_exports_match(self):
        csv = self.variant("one-row.csv", "Code,Value,Unit,Verdict\n01,12.30,kg,PASS\n")
        document = self.fixture_json(NORMAL_JSON)
        document["report"]["rows"].pop()
        json_export = self.variant_json("one-row.json", document)
        report = self.check(1, "fail", csv=csv, json_export=json_export)
        self.assert_issue(report, csv, "rows")
        self.assert_issue(report, json_export, "rows")

    def test_csv_bom_crlf_and_different_row_and_column_order(self):
        csv = self.variant(
            "reordered.csv",
            "\ufeffVerdict,Unit,Value,Code\r\nPASS,kg,0.08,1\r\nPASS,kg,12.30,01\r\n",
        )
        self.check(0, "pass", csv=csv)

    def test_literal_json_selectors_and_quoted_csv_fields(self):
        manifest = {
            "version": 1,
            "key": "code",
            "json_rows": ["report.rows"],
            "fields": {
                "code": {"type": "string", "csv": "Item", "json": ["item.code"]},
                "value": {
                    "type": "decimal", "scale": 2, "csv": "Reading", "json": ["value"]
                },
                "unit": {"type": "string", "csv": "Unit", "json": ["unit"]},
            },
            "rows": [{"code": "batch,\n01", "value": "12.30", "unit": "kg"}],
            "verdict": {"expected": "PASS", "csv": "Verdict", "json": ["status"]},
        }
        csv = self.variant("quoted.csv", 'Item,Reading,Unit,Verdict\r\n'
                           '"batch,\n01",12.30,kg,PASS\r\n')
        json_export = self.variant_json("literal-keys.json", {
            "report.rows": [{"item.code": "batch,\n01", "value": "12.30", "unit": "kg"}],
            "status": "PASS",
        })
        self.check(0, "pass", manifest=self.variant_json("selectors.json", manifest),
                   csv=csv, json_export=json_export)

    def test_selected_units_are_compared_as_exact_strings(self):
        csv = self.variant("changed-unit.csv", self.fixture_text(NORMAL_CSV).replace(
            "12.30,kg", "12.30,KG"
        ))
        report = self.check(1, "fail", csv=csv)
        self.assert_issue(report, csv, "unit")

    def test_required_csv_header_and_json_field_are_checked(self):
        csv = self.variant("missing-header.csv", self.fixture_text(NORMAL_CSV).replace(
            "Value", "Reading"
        ))
        document = self.fixture_json(NORMAL_JSON)
        del document["report"]["rows"][0]["reading"]["unit"]
        json_export = self.variant_json("missing-field.json", document)
        report = self.check(1, "fail", csv=csv, json_export=json_export)
        self.assert_issue(report, csv, "value")
        self.assert_issue(report, json_export, "unit")

    def test_fixed_point_requires_exact_scale_and_rejects_bad_types(self):
        csv = self.variant("wrong-scale.csv", self.fixture_text(NORMAL_CSV).replace(
            "12.30", "12.3"
        ))
        report = self.check(1, "fail", csv=csv)
        self.assert_issue(report, csv, "value")
        for lexeme in ('"12.3"', "12.300", "1.230e1", "true", "[]", "null"):
            with self.subTest(lexeme=lexeme):
                json_export = self.variant(
                    "wrong-scale-or-type.json",
                    self.fixture_text(NORMAL_JSON).replace('"12.30"', lexeme),
                )
                report = self.check(1, "fail", json_export=json_export)
                self.assert_issue(report, json_export, "value")

    def test_large_decimal_uses_original_numeric_digits(self):
        expected = "9007199254740993.01"
        manifest = self.variant(
            "large-expectation.json", self.fixture_text(EXPECTATION).replace("12.30", expected)
        )
        csv = self.variant("large.csv", self.fixture_text(NORMAL_CSV).replace("12.30", expected))
        normal = self.fixture_text(NORMAL_JSON)
        json_export = self.variant("large.json", normal.replace('"12.30"', expected))
        self.check(0, "pass", manifest=manifest, csv=csv, json_export=json_export)

        changed = self.variant("large-changed.json", normal.replace(
            '"12.30"', "9007199254740993.02"
        ))
        report = self.check(1, "fail", manifest=manifest, csv=csv, json_export=changed)
        self.assert_issue(report, changed, "value")

    def test_partial_missing_and_unconfigured_verdicts_are_unverified(self):
        normal = self.fixture_text(NORMAL_CSV)
        variants = (
            self.variant("blank-verdict.csv", normal.replace("12.30,kg,PASS", "12.30,kg,")),
            self.variant("absent-verdict.csv", normal.replace(",Verdict", "").replace(",PASS", "")),
        )
        for csv in variants:
            with self.subTest(csv=csv.name):
                report = self.check(3, "unverified", csv=csv)
                self.assertEqual(report["verdict_agreement"], "unverified")
                self.assert_issue(report, csv, "verdict")

        manifest = self.fixture_json(EXPECTATION)
        manifest["verdict"]["csv"] = None
        report = self.check(
            3, "unverified", manifest=self.variant_json("single-verdict-source.json", manifest)
        )
        self.assertEqual(report["verdict_agreement"], "unverified")

    def test_conflicting_csv_verdicts_fail_with_or_without_json_verdict(self):
        csv = self.variant("conflicting-verdict.csv", self.fixture_text(NORMAL_CSV).replace(
            "0.08,kg,PASS", "0.08,kg,FAIL"
        ))
        both_sources = self.check(1, "fail", csv=csv)
        self.assertEqual(both_sources["verdict_agreement"], "mismatch")
        self.assert_issue(both_sources, csv, "verdict")

        missing = EXAMPLES / "unavailable-verdict.json"
        one_source = self.check(1, "fail", csv=csv, json_export=missing)
        self.assertEqual(one_source["verdict_agreement"], "unverified")
        self.assert_issue(one_source, csv, "verdict")
        self.assert_issue(one_source, missing, "verdict")

    def test_partial_csv_evidence_cannot_hide_either_exports_wrong_verdict(self):
        partial = self.fixture_text(NORMAL_CSV).replace("12.30,kg,PASS", "12.30,kg,")
        csv = self.variant("partial-verdict.csv", partial)
        wrong_csv = self.variant(
            "partial-wrong-verdict.csv", partial.replace("0.08,kg,PASS", "0.08,kg,FAIL")
        )
        wrong_json = EXAMPLES / "wrong-verdict.json"
        for csv_export, json_export, source in (
            (csv, wrong_json, wrong_json),
            (wrong_csv, NORMAL_JSON, wrong_csv),
        ):
            with self.subTest(source=source):
                report = self.check(1, "fail", csv=csv_export, json_export=json_export)
                self.assertEqual(report["verdict_agreement"], "unverified")
                self.assert_issue(report, source, "verdict")

    def test_null_or_blank_json_verdict_is_unverified(self):
        document = self.fixture_json(NORMAL_JSON)
        for value in (None, "", " "):
            with self.subTest(value=value):
                document["report"]["verdict"] = value
                json_export = self.variant_json("unavailable.json", document)
                report = self.check(3, "unverified", json_export=json_export)
                self.assertEqual(report["verdict_agreement"], "unverified")
                self.assert_issue(report, json_export, "verdict")

    def test_nonstring_verdict_fails_without_claiming_agreement(self):
        document = self.fixture_json(NORMAL_JSON)
        document["report"]["verdict"] = True
        json_export = self.variant_json("wrong-verdict-type.json", document)
        csv = self.variant("no-csv-verdict.csv", self.fixture_text(NORMAL_CSV).replace(
            ",Verdict", ""
        ).replace(",PASS", ""))
        for csv_export in (NORMAL_CSV, csv):
            with self.subTest(csv=csv_export):
                report = self.check(1, "fail", csv=csv_export, json_export=json_export)
                self.assertEqual(report["verdict_agreement"], "unverified")
                self.assert_issue(report, json_export, "verdict")

    def test_no_rows_does_not_invent_a_csv_verdict(self):
        manifest = self.fixture_json(EXPECTATION)
        manifest["rows"] = []
        csv = self.variant("empty-rows.csv", "Code,Value,Unit,Verdict\n")
        json_export = self.variant_json("empty-rows.json", {
            "report": {"verdict": "PASS", "rows": []}
        })
        report = self.check(
            3, "unverified",
            manifest=self.variant_json("empty-expectation.json", manifest),
            csv=csv,
            json_export=json_export,
        )
        self.assertEqual(report["verdict_agreement"], "unverified")
        self.assert_issue(report, csv, "verdict")

    def test_semicolon_export_explains_how_to_reexport_without_changing_status(self):
        for header, value, code, status, count in (
            ("Code;Value;Unit;Verdict", "12.30", 1, "fail", 4),
            ("Code;Value;Unit;Verdict", "12,30", 2, "invalid", 1),
            ('"Code";"Value";"Unit";"Verdict"', "12.30", 2, "invalid", 1),
        ):
            with self.subTest(header=header, value=value):
                source = self.variant("regional.csv", f"\ufeff{header}\r\n01;{value};kg;PASS\r\n1;0.08;kg;PASS\r\n")
                report = self.check(code, status, csv=source)
                self.assertEqual(report["issue_count"], count)
                message = report["issues"][0]["message"]
                self.assertIn("semicolon", message)
                self.assertIn("comma-separated", message)
                text = run_cli("--manifest", EXPECTATION, "--csv", source, "--json", NORMAL_JSON)
                self.assertEqual(text.returncode, code)
                self.assertIn(message, text.stdout)
                self.assertEqual(text.stdout.count("semicolon"), 1)

    def test_semicolons_in_literal_headers_do_not_suggest_a_different_delimiter(self):
        for header in ('"Code;Value;Unit;Verdict"', "Code;Note", "Code,Value;Unit,Verdict"):
            with self.subTest(header=header):
                source = self.variant("literal.csv", header + "\n")
                report = self.check(1, "fail", csv=source)
                self.assertNotIn("semicolon", json.dumps(report["issues"]))

    def test_malformed_csv_and_ambiguous_headers_are_invalid(self):
        inputs = (
            'Code,Value,Unit,Verdict\n"01,12.30,kg,PASS\n',
            'Code,Value,Value,Unit,Verdict\n01,99.99,12.30,kg,PASS\n1,99.99,0.08,kg,PASS\n',
        )
        for content in inputs:
            with self.subTest(content=content):
                csv = self.variant("malformed.csv", content)
                report = self.check(2, "invalid", csv=csv)
                self.assert_issue(report, csv)

    def test_csv_quotes_must_be_escaped_inside_quoted_fields(self):
        prefix = "Code,Value,Unit,Verdict,Extra\n01,12.30,kg,PASS,"
        suffix = "\n1,0.08,kg,PASS,ok\n"
        invalid = self.variant("bare-quote.csv", prefix + 'x"y' + suffix)
        report = self.check(2, "invalid", csv=invalid)
        self.assert_issue(report, invalid, "csv")
        valid = self.variant("double-quote.csv", prefix + '"x""y,\nz"' + suffix)
        self.check(0, "pass", csv=valid)

    def test_invalid_headers_identify_the_affected_csv_columns(self):
        for header, location in (
            ("Code,Value,   ,Verdict", "column 3"),
            ("Code,Value,Unit,Verdict," + "a" * 129, "column 5"),
            ("Code,Value,Unit,Verdict,Unit", "columns 3 and 5"),
        ):
            with self.subTest(header=header):
                source = self.variant("headers.csv", header + "\r\n")
                report = self.check(2, "invalid", csv=source)
                self.assertEqual(report["issues"][0]["field"], "csv")
                self.assertIn(location, report["issues"][0]["message"])

    def test_bare_quote_location_uses_physical_lines_and_unicode_columns(self):
        for newline in ("\n", "\r", "\r\n"):
            with self.subTest(newline=newline):
                source = self.variant("bad.csv", newline.join([
                    '\ufeffCode,Value,Unit,Verdict', '01,12.30,"two', 'lines",PASS', '1,0.08,重"量,PASS',
                ]))
                report = self.check(2, "invalid", csv=source)
                message = report["issues"][0]["message"]
                self.assertIn("line 4, column 9", message)
                text = run_cli("--manifest", EXPECTATION, "--csv", source, "--json", NORMAL_JSON)
                self.assertEqual(text.returncode, 2)
                self.assertIn(message, text.stdout)

    def test_report_cap_keeps_the_later_files_parse_error(self):
        csv = self.variant("many-differences.csv", "Code,Value,Unit,Verdict\n"
                           + "UNEXPECTED,0.00,kg,PASS\n" * 110)
        invalid = EXAMPLES / "malformed.json"
        report = self.check(2, "invalid", csv=csv, json_export=invalid)
        self.assertGreater(report["issue_count"], 100)
        self.assertEqual(len(report["issues"]), 100)
        self.assertIn(str(csv), {issue["file"] for issue in report["issues"]})
        self.assertIn(str(invalid), {issue["file"] for issue in report["issues"]})

    def test_duplicate_json_members_cannot_hide_wrong_value(self):
        json_export = self.variant("duplicate-member.json", self.fixture_text(
            NORMAL_JSON
        ).replace('"value": "12.30"', '"value": "99.99", "value": "12.30"'))
        report = self.check(2, "invalid", json_export=json_export)
        self.assert_issue(report, json_export)

    def test_invalid_manifest_values_are_not_export_failures(self):
        cases = (("version", True), ("key", "missing"), ("json_rows", "report.rows"))
        for field, value in cases:
            with self.subTest(field=field):
                document = self.fixture_json(EXPECTATION)
                document[field] = value
                manifest = self.variant_json("bad-expectation.json", document)
                report = self.check(2, "invalid", manifest=manifest)
                self.assert_issue(report, manifest)

    def test_unreadable_and_non_utf8_input_are_invalid(self):
        missing = self.scratch / "missing.json"
        report = self.check(2, "invalid", json_export=missing)
        self.assert_issue(report, missing)

        csv = self.scratch / "non-utf8.csv"
        csv.write_bytes((ROOT / NORMAL_CSV).read_bytes() + b"\xff")
        report = self.check(2, "invalid", csv=csv)
        self.assert_issue(report, csv)

    def test_invalid_utf8_reports_byte_position_in_original_file(self):
        for prefix, position in ((b"", 4), (b"\xef\xbb\xbf", 7)):
            with self.subTest(prefix=prefix):
                csv = self.scratch / "invalid.csv"
                csv.write_bytes(prefix + "重".encode("utf-8") + b"\xff")
                report = self.check(2, "invalid", csv=csv)
                self.assertEqual(report["issues"][0]["message"], f"invalid UTF-8 near byte {position}")

    def test_file_size_bound_rejects_an_otherwise_valid_export(self):
        limit = 8 * 1024 * 1024
        original = (ROOT / NORMAL_JSON).read_bytes()
        json_export = self.scratch / "padded.json"
        json_export.write_bytes(original + b" " * (limit - len(original)))
        self.check(0, "pass", json_export=json_export)

        with json_export.open("ab") as padded_export:
            padded_export.write(b" ")
        report = self.check(2, "invalid", json_export=json_export)
        self.assert_issue(report, json_export)

    def test_report_is_deterministic_across_hash_seeds(self):
        args = (
            "--manifest", EXPECTATION, "--csv", EXAMPLES / "stripped-code.csv",
            "--json", EXAMPLES / "wrong-verdict.json", "--format", "json",
        )
        first = run_cli(*args, env={**os.environ, "PYTHONHASHSEED": "17"})
        second = run_cli(*args, env={**os.environ, "PYTHONHASHSEED": "29"})
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
        self.assertEqual(first.stdout, second.stdout)

    def test_default_text_output_names_the_difference(self):
        csv = EXAMPLES / "changed-value.csv"
        result = run_cli("--manifest", EXPECTATION, "--csv", csv, "--json", NORMAL_JSON)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(str(csv), result.stdout)
        self.assertIn("value", result.stdout.lower())

    def test_help_for_renamed_script_on_legacy_stdout(self):
        script = self.scratch / "导出 校验.py"
        script.write_bytes(CLI.read_bytes())
        result = subprocess.run(
            [sys.executable, str(script), "--help"], cwd=self.scratch, capture_output=True,
            timeout=10, env={**os.environ, "PYTHONIOENCODING": "ascii:strict"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--manifest", result.stdout.decode("ascii"))

    def test_version_and_usage(self):
        result = run_cli("--version")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.strip().endswith("1.0.0"), result.stdout)
        result = run_cli("--csv", NORMAL_CSV)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--manifest", result.stderr)


if __name__ == "__main__":
    unittest.main()
