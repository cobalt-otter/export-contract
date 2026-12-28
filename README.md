# ExportContract

一次导出，两种格式，一份独立预期。ExportContract 直接读取 CSV 和 JSON 文件，逐条核对主键、字段、单位、小数位数和总判定。即使两份导出把同一个数写错，也能指出差异。

**[中文离线快速入门](quickstart.zh-CN.html)** · [Synthetic examples](examples/) · [Changelog](CHANGELOG.md)

## 运行 / Run

Download and extract the source archive. Open a terminal in the directory containing `export_contract.py`. Python 3.9+ is the only runtime requirement. Run the file directly, or copy it wherever you keep your local tools. All checks run offline.

```sh
python3 export_contract.py --manifest examples/expectation.json --csv examples/normal.csv --json examples/normal.json
```

Windows uses the same arguments with `py -3` in place of `python3`. Add `--format json` for machine-readable output or `--format junit` for JUnit XML on stdout (suitable for redirecting to `report.xml`). Exit codes remain `0` pass, `1` fail, `2` invalid input and `3` unverified in every format; in JUnit XML all non-pass statuses (including `invalid` and `unverified`) produce `<failure>` cases so CI test-report viewers never show a misleading green pass. Use `--help` for usage and `--version` for the installed version.

首次试用时，将上面的 `normal.csv` 换成 `changed-value.csv`。两个文件仍各有两行，但 CSV 中货号 `01` 的重量变成了 `12.31`，预期是 `12.30 kg`。退出码会从 0 变为 1。将 CSV 恢复正常，再把 JSON 换成 `unavailable-verdict.json`，退出码为 3，表示缺少总判定证据。

## Write the expectation

Prepare the manifest from an approved test case or business rule **before** inspecting the export. Supply CSV and JSON from the same operation. The checker matches the facts you declare. If the application exposes a per-row operation ID in both formats, add it as a required string field to check provenance as well.

| Manifest member | Meaning |
| --- | --- |
| `version` | Integer `1`. |
| `json_rows` | Path from the JSON root to the record array. Use `[]` for a root array. Paths are arrays of literal, case-sensitive object names. |
| `fields` | Give each logical field a type, exact CSV header and JSON member path relative to each row. All declared fields and CSV headers are required. Additional export fields are allowed. |
| `key` | Name of a declared string field. Each expected and exported row must have a unique nonblank key. Order may differ. |
| `rows` | Independent expected rows, one entry per key. Their length sets the expected count. Declare a unit such as `kg` in its own string field. |
| `verdict` | `expected` is the overall verdict text. `csv` names a column repeated on each row. `json` is a path from the root to the overall verdict. Use `null` for an unavailable selector. |

**String fields** preserve exact text. `"01"` and `"1"` are different keys. A JSON number is invalid for a string field. Exact unit text matters, so `"kg"` differs from `"g"`.

**Decimal fields** specify `scale` from 0 to 18. Write expected decimals as JSON strings. CSV decimal cells and JSON decimal strings or number tokens must use an optional minus sign and ASCII fixed-point digits with exactly that scale. At scale 2, `12.30` passes, `12.3` fails precision, and `12.31` differs in value. Exponents, a leading plus and redundant leading zeros fail. Comparison uses exact decimal values and never rounds.

**Verdict agreement** requires evidence from each format. Every CSV row must supply the expected text, and the selected JSON verdict must also match. A missing, blank or null verdict leaves agreement unverified. An observed contradiction still fails the check, even if the other format lacks a verdict. An empty export has no CSV verdict evidence.

## Read the result

| Exit | JSON `status` | Meaning |
| ---: | --- | --- |
| 0 | `pass` | Both data sets match the manifest and the verdict is verified. |
| 1 | `fail` | An export contradicts the contract. Inspect the file and field in `issues`. |
| 2 | `invalid` | The checker could not use an input, for example malformed JSON or an invalid manifest. Incorrect CLI arguments also exit 2 and print usage. |
| 3 | `unverified` | Row data matched, but verdict evidence is incomplete. |

The report includes `verdict_agreement` independently of the overall `status`. A field mismatch can fail the data check while the verdicts still match. Treat exit 0 as the only fully verified result. Inputs are UTF-8 with optional BOM. CSV uses commas and double-quoted fields.

中文说明：`verdict_agreement` 衡量的是两种格式各自是否提供了**独立预期**要求的总判定（取值 `verified` / `mismatch` / `unverified`），而不是把 CSV 与 JSON 彼此直接对比；`--format junit` 输出 JUnit XML 供 CI 采集（`unverified` 在 XML 中也标为 failure，避免误绿），命令自身退出码不变。请始终坚持独立编写 manifest，本工具不提供也不建议从现有导出反推 manifest，否则两个格式共同出错时无法被发现。

## Input limits

Each regular input file may be up to 8 MiB. The checker accepts at most 10,000 rows, 256 CSV columns and 64 declared fields. Names are limited to 128 characters, selectors to 16 names and JSON nesting to 64 containers. The maximum length of a CSV cell or selected value is 4,096 characters. Duplicate CSV headers and JSON member names are invalid. Use doubled quotes inside a quoted CSV field.

The report gives the total `issue_count` and displays up to 100 diagnostics, preserving a sample from each affected file and severity. 中文提示：单文件上限 8 MiB、每份导出最多 10,000 行。大量差异发生时，报告仍保留每份出错文件的诊断。

## Check a browser download

1. Open the synthetic test case in your application. Export both formats from the same saved operation or immutable snapshot.
2. Save the original downloads together. Pass their paths to the CLI. Keep leading zeros and trailing decimal places intact by using the downloaded bytes directly.
3. In an existing Playwright test, wait for each download, save it with the framework’s download API, then invoke the CLI after both saves finish. The checker also works with manual downloads. No browser integration is required.

## Test locally

```sh
python3 -m unittest discover -s tests -v
```

The suite invokes the public CLI with synthetic files. The [workflow](.github/workflows/check.yml) exercises Windows, macOS and Linux. [MITNC-1.0](LICENSE) · [Dependency notices](NOTICE.md)

本分支中本项目有权授权的原创材料使用 [MITNC-1.0](LICENSE)。已发布的旧版、第三方组件和单独标注许可的快照，均保留各自的原许可。
