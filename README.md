# CSV Contract Check

Validate CSV exports against a small explicit JSON contract before importing them into downstream systems. CSV Contract Check reads records one at a time, checks schema and cell types, and reports row/column locations without printing CSV cell contents. It is a narrow offline quality gate, not a replacement for a database constraint engine.

## Quick start

Python 3.11+; no runtime dependencies. From a trusted checkout:

```sh
python -m csvcontractcheck examples/contract.json examples/valid.csv
python -m csvcontractcheck --json examples/contract.json examples/invalid.csv
```

A valid file exits 0. The invalid fixture exits 1 and reports three violations. Install from the checkout via `python -m pip install .` (requires setuptools and a build environment); then use `csv-contract-check` rather than `python -m csvcontractcheck`. No package-index release is implied by the project metadata.

## Contract

```json
{
  "columns": [
    {"name": "id", "type": "integer", "min": 1},
    {"name": "status", "type": "string", "enum": ["new", "done"]},
    {"name": "amount", "type": "number", "min": 0},
    {"name": "due", "type": "date", "nullable": true},
    {"name": "active", "type": "boolean"}
  ]
}
```

The top-level object must contain only `columns`, a nonempty ordered list of objects. Each object requires a unique nonempty `name` and a `type`; optionally specify `nullable` (default false). Header names and ordering must match exactly. All columns are required. Empty cells mean null; whitespace is not stripped. Text length counts Unicode code points.

| Type | Accepted nonempty values | Optional constraints |
| --- | --- | --- |
| string | Any text | `min_length`, `max_length` (nonnegative integers), `enum` (unique string literals) |
| integer | Signed or unsigned ASCII digits | Decimal `min`, `max` inclusive |
| number | Signed decimal notation, optional exponent; finite only | Decimal `min`, `max` inclusive |
| date | Gregorian calendar date, exact YYYY-MM-DD | none |
| boolean | Exact lowercase true or false | none |

Unknown keys, duplicate JSON keys, incompatible constraints and invalid bounds are rejected before CSV processing. For nullable cells, other constraints are applied only to nonempty values.

## Reports and exit status

`--json` emits one machine-readable report. Default output is concise text; `--max-errors N` (0–1000, default 20) controls the maximum retained examples, not the number of validation checks. CSV validation never prints cell values or column names. A record is numbered starting at 1 for the header, and `line` is its 1-based physical starting line (which may differ for quoted multiline fields). `column` is the 1-based field position. Multiple cell violations can count as more than one error. A row-width mismatch counts as one invalid row without trying to align its fields.

- **0:** complete valid CSV.
- **1:** data mismatch, missing/wrong header, malformed CSV or encoding failure. An incomplete report means processing stopped; counts cover completed data records only. Encoding errors omit location because buffered reads can fail ahead of record parsing.
- **2:** malformed contract, unreadable input, or CLI usage error.

Example output from the invalid fixture with `--json --max-errors 1`:

```json
{"valid": false, "complete": true, "rows": 2, "bad_rows": 2, "errors": 3, "examples": [{"code":"min","record":2,"line":2,"column":3}], "omitted_errors":2}
```

The default report keeps up to 20 examples.

## Limits and security

UTF-8 (with optional BOM), Python's comma CSV dialect with double quotes, CRLF/LF, and quoted multiline fields are supported. The standard library's strict reader rejects recognized malformed quoting but does not implement every RFC grammar restriction (for example, a quote in an unquoted field may be accepted). No automatic delimiter detection, type inference, cross-row uniqueness, foreign keys, or locale-specific parsing. JSON contract size is capped at 1 MiB; CSV fields at 131,072 characters. Per-column validators bind only contract constraints once per file; CSV values are not cached. After retained examples reach the configured cap, omitted violations are counted without constructing additional example records. Reports are bounded, but extremely wide rows and very large files can still consume memory and CPU. Run on trusted-size inputs; use OS/process limits for adversarial input. Only regular files are accepted (symlinks to regular files are followed). The tool checks paths before opening and file descriptors before reading, but is designed for stable user-selected local files, not directories that hostile processes can concurrently replace or modify. CSV Contract Check does not modify the CSV or contract, transmit data, or protect other software's logs. The CLI arguments may be visible to the operating system, so do not place secrets in file names. Programmatic validation uses a temporarily changed process-global CSV field limit and should not be invoked concurrently in threads.

## Development

```sh
python -m unittest discover -s tests -v
```

Report reproducible bugs with synthetic records only. Include redacted examples, expected behavior, and a regression test. Development was AI-assisted; contributors should review and test their changes and disclose AI assistance where required. Licensed MIT.
