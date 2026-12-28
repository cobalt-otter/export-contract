#!/usr/bin/env python3
"""Compare exported CSV and JSON against an independent expectation manifest."""

import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal
import io
import json
import os
import re
import stat
import sys
from typing import Optional, Union
import xml.etree.ElementTree as ET


VERSION = "1.1.0"
MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 10_000
MAX_COLUMNS = 256
MAX_FIELDS = 64
MAX_SELECTOR_DEPTH = 16
MAX_JSON_DEPTH = 64
MAX_NAME = 128
MAX_VALUE = 4096
MAX_SCALE = 18
MAX_ISSUES = 100
DECIMAL_SCALES = {str(scale) for scale in range(MAX_SCALE + 1)}

MISSING = object()
WRONG_CONTAINER = object()
EXIT_CODES = {"pass": 0, "fail": 1, "invalid": 2, "unverified": 3}


@dataclass(frozen=True)
class JsonNumber:
    """The token captured by the JSON decoder, before any rounding or coercion."""

    __slots__ = ("lexeme",)

    lexeme: str


@dataclass(frozen=True)
class Field:
    csv_column: str
    json_selector: tuple[str, ...]
    decimal_pattern: Optional[re.Pattern[str]] = None
    scale: int = 0


@dataclass(frozen=True)
class Verdict:
    expected: str
    csv_column: Optional[str]
    json_selector: Optional[tuple[str, ...]]


@dataclass(frozen=True)
class Contract:
    key: str
    json_rows: tuple[str, ...]
    fields: dict[str, Field]
    rows: dict[str, dict[str, Union[str, Decimal]]]
    verdict: Verdict


class InputError(Exception):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


class ValueLimit(ValueError):
    pass


class Issues:
    def __init__(self):
        self.first_by_source = {}
        self.other_samples = []
        self.count = 0
        self.severities = set()

    def add(self, file, field, code, message, *, severity="fail", row=None, key=None):
        self.count += 1
        self.severities.add(severity)
        group = (file, severity)
        if group in self.first_by_source and len(self.other_samples) >= MAX_ISSUES:
            return
        issue = {"file": file, "field": field, "code": code, "message": message}
        if row is not None:
            issue["row"] = row
        if key is not None:
            issue["key"] = key
        sample = (self.count, issue)
        if group in self.first_by_source:
            self.other_samples.append(sample)
        else:
            self.first_by_source[group] = sample

    def invalid(self, file, error):
        self.add(file, error.field, "invalid_input", str(error), severity="invalid")

    def report(self, verdict_agreement):
        if "invalid" in self.severities:
            status = "invalid"
        elif "fail" in self.severities:
            status = "fail"
        elif verdict_agreement == "unverified":
            status = "unverified"
        else:
            status = "pass"
        # Preserve a diagnostic for every affected file and severity at the cap.
        required = list(self.first_by_source.values())
        samples = required + self.other_samples[:MAX_ISSUES - len(required)]
        return {
            "status": status,
            "verdict_agreement": verdict_agreement,
            "issue_count": self.count,
            "issues": [issue for _, issue in sorted(samples)],
        }


def preview(value):
    if isinstance(value, Decimal):
        return preview(format(value, "f"))
    if isinstance(value, JsonNumber):
        return value.lexeme[:80] + ("..." if len(value.lexeme) > 80 else "")
    if isinstance(value, str):
        return ascii(value[:80]) + ("..." if len(value) > 80 else "")
    return type(value).__name__


def read_text(path):
    # Open nonblocking where available so that a FIFO cannot hold the CLI open.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise InputError("file", "expected a regular file")
            if info.st_size > MAX_BYTES:
                raise InputError("file", f"file exceeds {MAX_BYTES} bytes")
            data = stream.read(MAX_BYTES + 1)
    except (OSError, ValueError) as error:
        reason = getattr(error, "strerror", None) or str(error)
        raise InputError("file", f"cannot read input: {ascii(reason)}") from error
    if len(data) > MAX_BYTES:
        raise InputError("file", f"file exceeds {MAX_BYTES} bytes")
    try:
        # Decode before removing the BOM so errors refer to bytes in the original file.
        return data.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError as error:
        raise InputError("file", f"invalid UTF-8 near byte {error.start + 1}") from error


def unique_members(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise InputError("json", f"duplicate JSON member {preview(name)}")
        obj[name] = value
    return obj


def reject_constant(token):
    raise InputError("json", f"{token} is outside the JSON number syntax")


def read_json(path):
    try:
        document = json.loads(
            read_text(path),
            object_pairs_hook=unique_members,
            parse_int=JsonNumber,
            parse_float=JsonNumber,
            parse_constant=reject_constant,
        )
    except json.JSONDecodeError as error:
        raise InputError("json", f"line {error.lineno}, column {error.colno}: {error.msg}") from error
    except RecursionError as error:
        raise InputError("json", f"JSON nesting exceeds {MAX_JSON_DEPTH} containers") from error

    # Walk one branch at a time to avoid allocating a second copy of wide arrays.
    branches = [iter((document,))]
    while branches:
        item = next(branches[-1], MISSING)
        if item is MISSING:
            branches.pop()
        elif isinstance(item, (dict, list)):
            if len(branches) > MAX_JSON_DEPTH:
                raise InputError("json", f"JSON nesting exceeds {MAX_JSON_DEPTH} containers")
            branches.append(iter(item.values() if isinstance(item, dict) else item))
    return document


def check_csv_quotes(text):
    """csv.reader(strict=True) also accepts a bare quote in an unquoted cell."""
    opening = text.find('"')
    while opening >= 0:
        if opening and text[opening - 1] not in ",\r\n":
            # Count physical lines, including newlines inside quoted records.
            line = (1 + text.count("\n", 0, opening) + text.count("\r", 0, opening)
                    - text.count("\r\n", 0, opening))
            column = opening - max(text.rfind("\r", 0, opening), text.rfind("\n", 0, opening))
            raise InputError("csv", f"line {line}, column {column}: unexpected quote in unquoted field "
                             f"at character {opening + 1}")
        closing = text.find('"', opening + 1)
        while closing >= 0 and text.startswith('""', closing):
            closing = text.find('"', closing + 2)
        if closing < 0:
            return  # The strict reader reports the unterminated quoted field.
        opening = text.find('"', closing + 1)


def parse_csv(text):
    if "\0" in text:
        raise InputError("csv", "CSV contains a NUL character")
    check_csv_quotes(text)
    source = io.StringIO(text, newline="")
    original_limit = csv.field_size_limit(MAX_VALUE)
    result = []
    try:
        reader = csv.reader(source, dialect="excel", strict=True)
        header = next(reader, None)
        if not header:
            raise InputError("csv", "CSV header is missing")
        if len(header) > MAX_COLUMNS:
            raise InputError("csv", f"CSV header exceeds {MAX_COLUMNS} columns")
        positions = {}
        for index, name in enumerate(header):
            try:
                require_name(name, "csv")
            except InputError as error:
                raise InputError("csv", f"CSV header column {index + 1}: {error}") from error
            if name in positions:
                raise InputError("csv", f"duplicate CSV header {preview(name)} "
                                 f"in columns {positions[name] + 1} and {index + 1}")
            positions[name] = index
        for index, record in enumerate(reader, start=1):
            if index > MAX_ROWS:
                raise InputError("rows", f"CSV exceeds {MAX_ROWS} data rows")
            if len(record) != len(header):
                raise InputError(
                    "csv",
                    f"data row {index} ends at line {reader.line_num} and has "
                    f"{len(record)} columns, expected {len(header)}",
                )
            result.append(record)
    except csv.Error as error:
        raise InputError("csv", f"line {reader.line_num}: {error}") from error
    finally:
        csv.field_size_limit(original_limit)
    return positions, result


def require_members(value, required, field):
    if not isinstance(value, dict):
        raise InputError(field, "expected an object")
    missing = required - value.keys()
    extra = value.keys() - required
    if missing:
        raise InputError(field, f"missing member {preview(min(missing))}")
    if extra:
        raise InputError(field, f"unknown member {preview(min(extra))}")


def require_name(value, field):
    if not isinstance(value, str) or len(value) > MAX_NAME or not value.strip():
        raise InputError(field, f"expected a nonblank string of at most {MAX_NAME} characters")
    return value


def require_selector(value, field, *, allow_root=False):
    minimum = 0 if allow_root else 1
    if not isinstance(value, list) or not minimum <= len(value) <= MAX_SELECTOR_DEPTH:
        raise InputError(field, f"expected a selector array of {minimum} to {MAX_SELECTOR_DEPTH} names")
    return tuple(require_name(segment, field) for segment in value)


def selectors_overlap(first, second):
    size = min(len(first), len(second))
    return first[:size] == second[:size]


def field_mapping(value, location):
    if not isinstance(value, dict):
        raise InputError(location, "expected a field mapping object")
    kind = value.get("type")
    if kind == "string":
        require_members(value, {"type", "csv", "json"}, location)
        return Field(
            require_name(value["csv"], f"{location}.csv"),
            require_selector(value["json"], f"{location}.json"),
        )
    if kind != "decimal":
        raise InputError(f"{location}.type", "expected field type 'string' or 'decimal'")
    require_members(value, {"type", "csv", "json", "scale"}, location)
    scale = value["scale"]
    if not isinstance(scale, JsonNumber) or scale.lexeme not in DECIMAL_SCALES:
        raise InputError(f"{location}.scale", f"expected an integer from 0 to {MAX_SCALE}")
    precision = int(scale.lexeme)
    whole = r"-?(?:0|[1-9][0-9]*)"
    fractional = rf"\.[0-9]{{{precision}}}" if precision else ""
    return Field(
        require_name(value["csv"], f"{location}.csv"),
        require_selector(value["json"], f"{location}.json"),
        re.compile(whole + fractional),
        precision,
    )



def scalar(value, field):
    if field.decimal_pattern is not None and isinstance(value, JsonNumber):
        value = value.lexeme
    if not isinstance(value, str):
        expected = "a string" if field.decimal_pattern is None else "a decimal string or number"
        raise ValueError(f"expected {expected}, found {preview(value)}")
    if len(value) > MAX_VALUE:
        raise ValueLimit(f"value exceeds {MAX_VALUE} characters")
    if field.decimal_pattern is None:
        return value
    if not field.decimal_pattern.fullmatch(value):
        raise ValueError(f"expected fixed-point decimal with scale {field.scale}, found {preview(value)}")
    return Decimal(value)


def read_manifest(path):
    document = read_json(path)
    require_members(document, {"version", "key", "json_rows", "fields", "rows", "verdict"}, "manifest")
    if document["version"] != JsonNumber("1"):
        raise InputError("version", "manifest version must be the integer 1")

    key = require_name(document["key"], "key")
    json_rows = require_selector(document["json_rows"], "json_rows", allow_root=True)

    raw_fields = document["fields"]
    if not isinstance(raw_fields, dict) or not 1 <= len(raw_fields) <= MAX_FIELDS:
        raise InputError("fields", f"expected an object with 1 to {MAX_FIELDS} field mappings")
    fields = {}
    csv_columns = set()
    for name, value in raw_fields.items():
        require_name(name, "fields")
        field = field_mapping(value, f"fields.{name}")
        if field.csv_column in csv_columns:
            raise InputError(name, f"CSV column is mapped more than once: {preview(field.csv_column)}")
        if any(selectors_overlap(field.json_selector, other.json_selector) for other in fields.values()):
            raise InputError(name, "JSON selector overlaps another field selector")
        fields[name] = field
        csv_columns.add(field.csv_column)
    if key not in fields or fields[key].decimal_pattern is not None:
        raise InputError("key", "key must name a declared string field")

    raw_rows = document["rows"]
    if not isinstance(raw_rows, list) or len(raw_rows) > MAX_ROWS:
        raise InputError("rows", f"expected an array of at most {MAX_ROWS} rows")
    rows = {}
    required = set(fields)
    for index, row in enumerate(raw_rows, 1):
        require_members(row, required, f"rows[{index}]")
        expected_row = {}
        for name, field in fields.items():
            try:
                if field.decimal_pattern is not None and not isinstance(row[name], str):
                    raise ValueError("manifest decimal expectations must be strings")
                expected_row[name] = scalar(row[name], field)
            except ValueError as error:
                raise InputError(name, f"manifest row {index}: {error}") from error
        row_key = expected_row[key]
        if not row_key.strip():
            raise InputError(key, f"manifest row {index} needs a nonblank string key")
        if row_key in rows:
            raise InputError(key, f"manifest row {index} repeats key {preview(row_key)}")
        rows[row_key] = expected_row

    raw_verdict = document["verdict"]
    require_members(raw_verdict, {"expected", "csv", "json"}, "verdict")
    expected = raw_verdict["expected"]
    if not isinstance(expected, str) or len(expected) > MAX_VALUE or not expected.strip():
        raise InputError("verdict.expected", f"expected a nonblank string of at most {MAX_VALUE} characters")
    csv_column = raw_verdict["csv"]
    if csv_column is not None:
        require_name(csv_column, "verdict.csv")
    json_selector = raw_verdict["json"]
    if json_selector is not None:
        json_selector = require_selector(json_selector, "verdict.json")
        if selectors_overlap(json_rows, json_selector):
            raise InputError("verdict.json", "JSON verdict and rows selectors cannot overlap")
    return Contract(key, json_rows, fields, rows, Verdict(expected, csv_column, json_selector))


def select(value, selector):
    for member in selector:
        if value is MISSING or value is None:
            return MISSING
        if not isinstance(value, dict):
            return WRONG_CONTAINER
        value = value.get(member, MISSING)
    return value


def compare_rows(contract, file, row_count, projected_rows, issues, *, key_available=True):
    if row_count != len(contract.rows):
        issues.add(file, "rows", "row_count", f"expected {len(contract.rows)} rows, found {row_count}")

    seen = set()
    for index, row in enumerate(projected_rows, 1):
        if row is None:
            issues.add(file, "rows", "malformed_row", "expected an object", row=index)
            continue

        key = row.get(contract.key)
        expected = None
        if not isinstance(key, str) or len(key) > MAX_VALUE:
            key = None
        elif not key.strip():
            issues.add(file, contract.key, "blank_key", "expected a nonblank string key", row=index)
            key = None
        else:
            if key in seen:
                issues.add(file, contract.key, "duplicate_key", "key occurs more than once", row=index, key=key)
            seen.add(key)
            expected = contract.rows.get(key)
            if expected is None:
                issues.add(file, contract.key, "unexpected_key", "key is absent from manifest", row=index, key=key)

        for name, value in row.items():
            if value is MISSING:
                issues.add(file, name, "missing_field", "selected field is missing", row=index, key=key)
                continue
            if value is WRONG_CONTAINER:
                issues.add(file, name, "malformed_field", "selector requires an object", row=index, key=key)
                continue
            try:
                actual = scalar(value, contract.fields[name])
            except ValueLimit as error:
                issues.add(file, name, "value_limit", str(error), row=index, key=key, severity="invalid")
                continue
            except ValueError as error:
                issues.add(file, name, "malformed_field", str(error), row=index, key=key)
                continue
            if expected is not None and actual != expected[name]:
                issues.add(
                    file, name, "value_mismatch",
                    f"expected {preview(expected[name])}, found {preview(actual)}",
                    row=index, key=key,
                )

    if key_available:
        for key in contract.rows:
            if key not in seen:
                issues.add(file, contract.key, "missing_key", "manifest key is missing from export", key=key)


def verdict_unavailable(file, issues, reason, row=None):
    issues.add(file, "verdict", "unavailable_verdict", reason, row=row, severity="unverified")


def inspect_verdict(file, expected, positions_and_values, issues):
    complete = True
    differs = False
    for index, value in positions_and_values:
        if value is MISSING or value is None:
            verdict_unavailable(file, issues, "verdict is missing or null", row=index)
            complete = False
        elif not isinstance(value, str):
            issues.add(file, "verdict", "malformed_verdict", "expected a string at verdict selector", row=index)
            complete = False
        elif len(value) > MAX_VALUE:
            issues.add(file, "verdict", "value_limit", f"verdict exceeds {MAX_VALUE} characters",
                       row=index, severity="invalid")
            complete = False
        elif not value.strip():
            verdict_unavailable(file, issues, "verdict is blank", row=index)
            complete = False
        elif value != expected:
            issues.add(
                file, "verdict", "verdict_mismatch",
                f"expected {preview(expected)}, found {preview(value)}",
                row=index,
            )
            differs = True
    if not complete:
        return "unverified"
    return "mismatch" if differs else "verified"


def semicolon_hint(text, contract):
    # Only diagnose a simple first line. Never reinterpret the data as a different dialect.
    header = re.match(r"[^\r\n]*", text)[0]
    if "," in header or not 0 < header.count(";") < MAX_COLUMNS:
        return ""
    expected = {field.csv_column for field in contract.fields.values()}
    if contract.verdict.csv_column is not None:
        expected.add(contract.verdict.csv_column)
    if len(expected) < 2 or header in expected:
        return ""
    try:
        columns = next(csv.reader([header], delimiter=";", strict=True))
    except csv.Error:
        return ""
    if expected.issubset(columns):
        return ". The header looks semicolon-separated. Re-export as comma-separated UTF-8 CSV."
    return ""


def read_csv(path, contract):
    text = read_text(path)
    try:
        header, records = parse_csv(text)
    except InputError as error:
        hint = semicolon_hint(text, contract)
        if not hint:
            raise
        raise InputError(error.field, str(error) + hint) from error
    hint = semicolon_hint(text, contract) if len(header) == 1 else ""
    return header, records, hint


def check_csv(path, contract, issues):
    header, records, hint = read_csv(path, contract)
    selected = {}
    for name, field in contract.fields.items():
        if field.csv_column in header:
            selected[name] = header[field.csv_column]
        else:
            issues.add(path, name, "missing_column", f"missing CSV column {preview(field.csv_column)}{hint}")
            hint = ""
    projected = ({name: row[index] for name, index in selected.items()} for row in records)
    compare_rows(contract, path, len(records), projected, issues, key_available=contract.key in selected)

    column = contract.verdict.csv_column
    if column is None:
        verdict_unavailable(path, issues, "manifest has no CSV verdict selector")
    elif column not in header:
        verdict_unavailable(path, issues, f"CSV verdict column {preview(column)} is missing")
    elif not records:
        verdict_unavailable(path, issues, "CSV contains no data rows carrying a verdict")
    else:
        values = ((index, row[header[column]]) for index, row in enumerate(records, 1))
        return inspect_verdict(path, contract.verdict.expected, values, issues)
    return "unverified"


def json_projection(records, fields):
    for row in records:
        if isinstance(row, dict):
            yield {name: select(row, field.json_selector) for name, field in fields.items()}
        else:
            yield None


def check_json(path, contract, issues):
    document = read_json(path)
    records = select(document, contract.json_rows)
    if not isinstance(records, list):
        issues.add(path, "rows", "malformed_rows", "expected an array at the JSON rows selector")
    elif len(records) > MAX_ROWS:
        raise InputError("rows", f"JSON exceeds {MAX_ROWS} data rows")
    else:
        compare_rows(contract, path, len(records), json_projection(records, contract.fields), issues)

    if contract.verdict.json_selector is None:
        verdict_unavailable(path, issues, "manifest has no JSON verdict selector")
        return "unverified"
    value = select(document, contract.verdict.json_selector)
    return inspect_verdict(path, contract.verdict.expected, ((None, value),), issues)


def verify(manifest, csv_path, json_path):
    issues = Issues()
    try:
        contract = read_manifest(manifest)
    except InputError as error:
        issues.invalid(manifest, error)
        return issues.report("unverified")

    verdicts = []
    for check, path in ((check_csv, csv_path), (check_json, json_path)):
        try:
            verdicts.append(check(path, contract, issues))
        except InputError as error:
            issues.invalid(path, error)
            verdicts.append("unverified")
    if "unverified" in verdicts:
        agreement = "unverified"
    elif "mismatch" in verdicts:
        agreement = "mismatch"
    else:
        agreement = "verified"
    return issues.report(agreement)


def terminal_label(value):
    clean = "".join(character if character.isprintable() else ascii(character)[1:-1]
                    for character in value)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return clean.encode(encoding, errors="backslashreplace").decode(encoding)


def print_text(report):
    print(f"{report['status'].upper()} (verdict agreement: {report['verdict_agreement']})")
    for issue in report["issues"]:
        location = f"{terminal_label(issue['file'])} field {terminal_label(issue['field'])}"
        if "row" in issue:
            location += f", row {issue['row']}"
        if "key" in issue:
            location += f", key {preview(issue['key'])}"
        print(f"{location}: {issue['message']}")
    omitted = report["issue_count"] - len(report["issues"])
    if omitted:
        print(f"{omitted} additional issues omitted")


def _xml_safe(value, limit=2000):
    text = "".join(
        char for char in str(value)
        if char in "\t\n\r"
        or 0x20 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD
        or 0x10000 <= ord(char) <= 0x10FFFF
    )
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_junit(report):
    """Render a JUnit testsuite; every non-pass report maps to failure cases."""
    status = report["status"]
    issues = list(report.get("issues", [])) if status != "pass" else [None]
    if status != "pass" and not issues:
        issues = [{"code": status, "field": "report", "message": "non-pass status without listed samples"}]
    failures = 0 if status == "pass" else len(issues)
    suite = ET.Element("testsuite", {
        "name": "export-contract", "tests": str(len(issues)),
        "failures": str(failures), "errors": "0", "skipped": "0",
    })
    for item in issues:
        case = ET.SubElement(suite, "testcase", {
            "classname": "export-contract",
            "name": "pass" if item is None else _xml_safe(f"{item.get('code', status)}: {item.get('field', 'check')}"),
        })
        if item is not None:
            failure = ET.SubElement(case, "failure", {
                "message": _xml_safe(item.get("message", status)),
                "type": _xml_safe(status),
            })
            failure.text = _xml_safe(json.dumps(item, ensure_ascii=False, sort_keys=True), limit=8000)
    xml_text = ET.tostring(suite, encoding="unicode")
    # Keep redirected output safe on legacy console encodings via numeric character refs.
    return '<?xml version="1.0" encoding="utf-8"?>\n' + xml_text.encode("ascii", "xmlcharrefreplace").decode("ascii") + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Exit codes: 0 pass, 1 fail, 2 invalid input or usage, 3 unverified verdict.",
    )
    parser.prog = terminal_label(parser.prog)
    parser.add_argument("--manifest", required=True, help="independent v1 expectation manifest (JSON)")
    parser.add_argument("--csv", required=True, help="downloaded CSV file")
    parser.add_argument("--json", required=True, help="downloaded JSON file")
    parser.add_argument("--format", choices=("text", "json", "junit"), default="text", help="report format")
    parser.add_argument("--version", action="version", version=f"ExportContract {VERSION}")
    args = parser.parse_args(argv)

    report = verify(args.manifest, args.csv, args.json)
    if args.format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=True))
    elif args.format == "junit":
        sys.stdout.write(render_junit(report))
    else:
        print_text(report)
    return EXIT_CODES[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
