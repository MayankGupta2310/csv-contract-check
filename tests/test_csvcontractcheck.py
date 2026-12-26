import contextlib
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from csvcontractcheck.cli import (
    FIELD_LIMIT, ContractError, cell_errors, load_contract, main, validate,
)

ROOT = Path(__file__).resolve().parents[1]


class CsvContractCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.contract_path = Path(self.temp.name) / "contract.json"
        self.csv_path = Path(self.temp.name) / "rows.csv"

    def columns(self, *items):
        self.contract_path.write_text(json.dumps({"columns": list(items)}), encoding="utf-8")
        return load_contract(self.contract_path)

    def check(self, columns, data, max_errors=20):
        self.csv_path.write_bytes(data)
        return validate(self.csv_path, columns, max_errors)

    def test_good_fixture(self):
        result = validate(ROOT / "examples/valid.csv", load_contract(ROOT / "examples/contract.json"))
        self.assertEqual(result.as_dict(), {
            "valid": True, "complete": True, "rows": 2, "bad_rows": 0,
            "errors": 0, "examples": [], "omitted_errors": 0,
        })

    def test_invalid_fixture(self):
        result = validate(ROOT / "examples/invalid.csv", load_contract(ROOT / "examples/contract.json"))
        self.assertEqual((result.rows, result.bad_rows, result.errors), (2, 2, 3))
        self.assertEqual([x["code"] for x in result.examples], ["min", "type", "enum"])
        self.assertTrue(result.complete)

    def test_bom_crlf_and_multiline(self):
        columns = self.columns({"name": "message", "type": "string", "max_length": 7})
        result = self.check(columns, b'\xef\xbb\xbfmessage\r\n"ab\r\ncd"\r\n"abcdefgh"\r\n')
        self.assertEqual(result.examples, [{"code": "max_length", "record": 3, "line": 4, "column": 1}])
        self.assertEqual(result.bad_rows, 1)

    def test_exact_header_and_order(self):
        cols = self.columns({"name": "a", "type": "string"}, {"name": "b", "type": "string"})
        for data in (b"b,a\n1,2\n", b"a,a\n1,2\n", b"a,b,c\n", b"a\n"):
            with self.subTest(data=data):
                result = self.check(cols, data)
                self.assertFalse(result.complete)
                self.assertEqual(result.examples, [{"code": "header_mismatch", "record": 1, "line": 1}])
                self.assertEqual(result.rows, 0)

    def test_empty_file(self):
        cols = self.columns({"name": "x", "type": "string"})
        self.assertEqual(self.check(cols, b"").examples[0]["code"], "missing_header")

    def test_header_only_is_valid(self):
        cols = self.columns({"name": "x", "type": "string"})
        self.assertTrue(self.check(cols, b"x\n").as_dict()["valid"])

    def test_width_and_blank_rows(self):
        cols = self.columns({"name": "x", "type": "string"}, {"name": "y", "type": "string"})
        result = self.check(cols, b"x,y\n1\n1,2,3\n\n1,2\n")
        self.assertEqual((result.rows, result.bad_rows, result.errors), (4, 3, 3))
        self.assertTrue(all(x["code"] == "row_width" for x in result.examples))

    def test_nullable_and_whitespace(self):
        cols = self.columns({"name": "a", "type": "string", "nullable": True, "min_length": 2},
                            {"name": "b", "type": "integer"})
        result = self.check(cols, b"a,b\n,1\n ,2\nhello,\nhello, 2\n")
        self.assertEqual([x["code"] for x in result.examples], ["min_length", "null", "type"])

    def test_decimal_bounds_and_types(self):
        cols = self.columns({"name": "x", "type": "number", "min": 0.1, "max": 0.3})
        result = self.check(cols, b"x\n0.1\n3e-1\n.2\n0.30000000000000001\n0.099\nNaN\nInfinity\n--1\n")
        self.assertEqual([x["code"] for x in result.examples], ["max", "min", "type", "type", "type"])

    def test_integer_strict_ascii(self):
        cols = self.columns({"name": "x", "type": "integer"})
        result = self.check(cols, "x\n+1\n-2\n0\n1.0\n1e3\n١\n 1\n".encode())
        self.assertEqual((result.rows, result.errors), (7, 4))

    def test_dates_and_boolean(self):
        cols = self.columns({"name": "a", "type": "date"}, {"name": "b", "type": "boolean"})
        result = self.check(cols, b"a,b\n2024-02-29,true\n2023-02-29,false\n20240229,TRUE\n2024-2-1,1\n")
        self.assertEqual((result.rows, result.bad_rows, result.errors), (4, 3, 5))

    def test_string_constraints_unicode_and_enum(self):
        cols = self.columns({"name": "x", "type": "string", "min_length": 1,
                             "max_length": 1, "enum": ["é"]})
        result = self.check(cols, "x\né\né\nsecret\n".encode())
        self.assertEqual([x["code"] for x in result.examples], ["max_length", "enum", "max_length", "enum"])

    def test_malformed_quoting_incomplete(self):
        cols = self.columns({"name": "x", "type": "string"})
        result = self.check(cols, b'x\nokay\n"secret\n')
        self.assertFalse(result.complete)
        self.assertEqual(result.rows, 1)
        self.assertEqual(result.examples, [{"code": "csv_parse", "record": 3, "line": 3}])

    def test_bad_encoding(self):
        cols = self.columns({"name": "x", "type": "string"})
        result = self.check(cols, b"x\n\xff")
        self.assertFalse(result.complete)
        self.assertEqual(result.examples[0], {"code": "encoding", "record": None})

    def test_field_limit_and_restoration(self):
        cols = self.columns({"name": "x", "type": "string"})
        original = csv.field_size_limit()
        result = self.check(cols, b"x\n" + b"a" * (FIELD_LIMIT + 1) + b"\n")
        self.assertEqual(result.examples[0]["code"], "csv_parse")
        self.assertEqual(csv.field_size_limit(), original)
        self.assertFalse(result.complete)

    def test_retention_bounded(self):
        cols = self.columns({"name": "x", "type": "integer"})
        for limit in (0, 2, 20):
            result = self.check(cols, b"x\n" + b"secret\n" * 1000, limit)
            self.assertEqual(result.errors, 1000)
            self.assertEqual(len(result.examples), limit)
            self.assertEqual(result.as_dict()["omitted_errors"], 1000 - limit)

    def test_cap_crossed_mid_cell_preserves_counts_and_order(self):
        cols = self.columns({"name": "x", "type": "string", "min_length": 5,
                             "enum": ["right"]})
        full = self.check(cols, b"x\na\nb\n").as_dict()
        self.assertEqual(full["errors"], 4)
        self.assertEqual([x["code"] for x in full["examples"]],
                         ["min_length", "enum", "min_length", "enum"])
        for limit in (0, 1, 2, 3, 4, 1000):
            result = self.check(cols, b"x\na\nb\n", limit).as_dict()
            self.assertEqual(result["examples"], full["examples"][:limit])
            self.assertEqual(result["errors"], 4)
            self.assertEqual(result["bad_rows"], 2)
            self.assertEqual(result["omitted_errors"], max(0, 4 - limit))

    def test_compiled_checks_preserve_nullable_and_numeric_boundaries(self):
        cols = self.columns({"name": "x", "type": "integer", "nullable": True,
                             "min": -1, "max": 1},
                            {"name": "n", "type": "number", "min": -1, "max": 1})
        data = b'x,n\n,+.1\n-0001,-1.\n+1,1e0\n2,1.000000001\n-2,-1.000000001\n+,-.\n'
        result = self.check(cols, data)
        self.assertEqual(result.bad_rows, 3)
        self.assertEqual([x["code"] for x in result.examples],
                         ["max", "max", "min", "min", "type", "type"])
        # Public iterator still works and yields the same symbolic errors.
        self.assertEqual(list(cell_errors("", cols[0])), [])
        iterator = cell_errors("2", cols[0])
        self.assertEqual(next(iterator), "max")
        with self.assertRaises(StopIteration):
            next(iterator)

    def test_invalid_contract_schemas(self):
        cases = [
            {}, {"columns": []}, {"columns": [], "extra": 1},
            {"columns": [{"name": "", "type": "string"}]},
            {"columns": [{"name": "a", "type": "unknown"}]},
            {"columns": [{"name": "a", "type": ["integer"]}]},
            {"columns": [{"name": "a", "type": "integer", "nullable": 1}]},
            {"columns": [{"name": "a", "type": "integer", "min": True}]},
            {"columns": [{"name": "a", "type": "integer", "min": 3, "max": 2}]},
            {"columns": [{"name": "a", "type": "string", "min": 0}]},
            {"columns": [{"name": "a", "type": "date", "enum": ["a"]}]},
            {"columns": [{"name": "a", "type": "string", "enum": ["a", "a"]}]},
            {"columns": [{"name": "a", "type": "string", "max_length": None}]},
            {"columns": [{"name": "a", "type": "string", "min_length": 5, "max_length": 4}]},
            {"columns": [{"name": "a", "type": "string", "unknown": "secret"}]},
            {"columns": [{"name": "a", "type": "string"}, {"name": "a", "type": "integer"}]},
        ]
        for contract in cases:
            with self.subTest(contract=contract):
                self.contract_path.write_text(json.dumps(contract), encoding="utf-8")
                with self.assertRaises(ContractError):
                    load_contract(self.contract_path)

    def test_json_duplicates_nonfinite_and_bom(self):
        for raw in (b'{"columns":[{"name":"a","name":"b","type":"string"}]}',
                    b'{"columns":[{"name":"a","type":"number","min":NaN}]}', b'\xff', b'[]'):
            self.contract_path.write_bytes(raw)
            with self.assertRaises(ContractError):
                load_contract(self.contract_path)
        self.contract_path.write_bytes(b'\xef\xbb\xbf{"columns":[{"name":"x","type":"string"}]}')
        self.assertEqual(load_contract(self.contract_path)[0].name, "x")

    def test_contract_size_limit(self):
        self.contract_path.write_bytes(b" " * (1024 * 1024 + 1))
        with self.assertRaisesRegex(ContractError, "size limit"):
            load_contract(self.contract_path)

    def test_cli_safe_reports_and_exit_codes(self):
        self.columns({"name": "private-header", "type": "integer"})
        self.csv_path.write_bytes(b"private-header\nprivate-cell\n")
        for args in ([], ["--json"]):
            proc = subprocess.run([sys.executable, "-m", "csvcontractcheck", str(self.contract_path),
                                   str(self.csv_path), *args], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            output = proc.stdout + proc.stderr
            self.assertNotIn("private-header", output)
            self.assertNotIn("private-cell", output)
            if args:
                self.assertEqual(json.loads(proc.stdout)["errors"], 1)
        self.contract_path.write_text('{"secret": "private-contract"}')
        proc = subprocess.run([sys.executable, "-m", "csvcontractcheck", str(self.contract_path),
                               str(self.csv_path)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("private-contract", proc.stdout + proc.stderr)
        self.csv_path.write_bytes(b"private-header\n1\n")
        self.columns({"name": "private-header", "type": "integer"})
        proc = subprocess.run([sys.executable, "-m", "csvcontractcheck", str(self.contract_path),
                               str(self.csv_path)], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)

    def test_cli_unreadable_file_and_bad_limit(self):
        self.columns({"name": "x", "type": "integer"})
        for args in ([], ["--max-errors", "-1"], ["--max-errors", "1001"]):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exc:
                main([str(self.contract_path), str(self.csv_path), *args])
            self.assertEqual(exc.exception.code, 2)
            if not args:
                self.assertNotIn(str(self.csv_path), stderr.getvalue())

    def test_reject_directory_inputs(self):
        cols = self.columns({"name": "x", "type": "integer"})
        with self.assertRaises(OSError):
            load_contract(self.temp.name)
        with self.assertRaises(OSError):
            validate(self.temp.name, cols)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX FIFO test")
    def test_fifo_never_blocks(self):
        self.columns({"name": "x", "type": "integer"})
        self.csv_path.write_bytes(b"x\n1\n")
        fifo = Path(self.temp.name) / "blocked"
        os.mkfifo(fifo)
        for contract, csv_file in ((fifo, self.csv_path), (self.contract_path, fifo)):
            proc = subprocess.run(
                [sys.executable, "-m", "csvcontractcheck", str(contract), str(csv_file)],
                cwd=ROOT, capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn(str(fifo), proc.stderr)

    def test_csv_read_only(self):
        cols = self.columns({"name": "x", "type": "integer"})
        data = b"x\n2\n"
        self.check(cols, data)
        self.assertEqual(self.csv_path.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
