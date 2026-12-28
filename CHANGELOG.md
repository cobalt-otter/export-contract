# Changelog

## 1.1.0

- Added `--format junit` on stdout for JUnit XML ingestion by CI. Exit codes remain 0/1/2/3; every non-pass report (fail, invalid, unverified) maps to `<failure>` cases so XML-only consumers cannot mistake unverified results for success. Output is ASCII-safe via XML numeric character references and strips XML 1.0-illegal control characters.
- Clarified documentation of `verdict_agreement` semantics and documented why reverse-generating manifests from exports is intentionally unsupported.

## 1.0.0 · 2026-12-03

- Check CSV and JSON export bytes against one independently authored manifest.
- Match records by typed string keys, validate units and exact decimal scale, and evaluate verdict evidence from each format.
- Emit a human-readable or JSON report and distinct exit codes for pass, mismatch, invalid input and unverified verdict.
- Include paired synthetic exports, five failure or incomplete-evidence examples, a Chinese offline quickstart and a cross-platform CLI test suite.
