"""Validate UTF-8 CSV records against an explicit, strict JSON contract."""

import argparse
import csv
import datetime as dt
from decimal import Decimal, InvalidOperation
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__

CONTRACT_LIMIT = 1024 * 1024
FIELD_LIMIT = 131_072
TYPES = {"string", "integer", "number", "boolean", "date"}
INT = re.compile(r"[+-]?[0-9]+\Z")
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def _regular_opener(path, flags):
    """Reject special files before reading; recheck the opened descriptor."""
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError("input must be a regular file")
    # Non-blocking FIFO open is used where supported if a path is swapped
    # between stat and open; ordinary regular files are unaffected.
    fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("input must be a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


class ContractError(ValueError):
    """The contract is invalid. Messages never contain input values."""


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ContractError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_):
    raise ContractError("non-finite JSON number")


def _number(value):
    if type(value) not in (int, Decimal):
        raise ContractError("numeric bound must be a JSON number")
    value = Decimal(value)
    if not value.is_finite():
        raise ContractError("numeric bound must be finite")
    return value


@dataclass(frozen=True)
class Column:
    name: str
    kind: str
    nullable: bool
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    min_length: int | None = None
    max_length: int | None = None
    enum: frozenset[str] | None = None


def load_contract(path):
    """Read and validate a small JSON contract; reject unknown keys."""
    with open(Path(path), "rb", opener=_regular_opener) as stream:
        raw = stream.read(CONTRACT_LIMIT + 1)
    if len(raw) > CONTRACT_LIMIT:
        raise ContractError("contract exceeds size limit")
    try:
        data = json.loads(
            raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys,
            parse_float=Decimal, parse_constant=_reject_constant,
        )
    except (ValueError, InvalidOperation, UnicodeError, RecursionError) as exc:
        raise ContractError("invalid JSON contract") from None
    if type(data) is not dict or set(data) != {"columns"}:
        raise ContractError("expected object containing only columns")
    if type(data["columns"]) is not list or not data["columns"]:
        raise ContractError("columns must be a nonempty array")
    columns, names = [], set()
    for index, item in enumerate(data["columns"], 1):
        try:
            if type(item) is not dict:
                raise ContractError("column must be an object")
            required = {"name", "type"}
            optional = {"nullable", "min", "max", "min_length", "max_length", "enum"}
            if not required <= item.keys() or set(item) - required - optional:
                raise ContractError("unexpected or missing column keys")
            name, kind = item["name"], item["type"]
            if type(name) is not str or not name or name in names:
                raise ContractError("column name must be nonempty and unique")
            if type(kind) is not str or kind not in TYPES:
                raise ContractError("unsupported column type")
            nullable = item.get("nullable", False)
            if type(nullable) is not bool:
                raise ContractError("nullable must be boolean")
            low = high = min_len = max_len = choices = None
            if "min" in item or "max" in item:
                if kind not in {"integer", "number"}:
                    raise ContractError("min/max require a numeric type")
                low = _number(item["min"]) if "min" in item else None
                high = _number(item["max"]) if "max" in item else None
                if low is not None and high is not None and low > high:
                    raise ContractError("min exceeds max")
            if "min_length" in item or "max_length" in item or "enum" in item:
                if kind != "string":
                    raise ContractError("length and enum require string type")
                min_len, max_len = item.get("min_length"), item.get("max_length")
                for key in ("min_length", "max_length"):
                    if key in item and (type(item[key]) is not int or item[key] < 0):
                        raise ContractError("length must be nonnegative integer")
                if min_len is not None and max_len is not None and min_len > max_len:
                    raise ContractError("min_length exceeds max_length")
                if "enum" in item:
                    values = item["enum"]
                    if type(values) is not list or not values or any(type(v) is not str for v in values):
                        raise ContractError("enum must contain nonempty list of strings")
                    choices = frozenset(values)
                    if len(choices) != len(values):
                        raise ContractError("enum values must be unique")
        except ContractError as exc:
            raise ContractError(f"column {index}: {exc}") from None
        names.add(name)
        columns.append(Column(name, kind, nullable, low, high, min_len, max_len, choices))
    return tuple(columns)


def _compile_validator(column):
    """Bind schema constraints once instead of branching on type per CSV cell."""
    nullable = column.nullable
    null_errors = () if nullable else ("null",)
    kind = column.kind

    if kind == "string":
        min_length = column.min_length
        max_length = column.max_length
        enum = column.enum

        def validate_string(value):
            if value == "":
                return null_errors
            errors = ()
            if min_length is not None and len(value) < min_length:
                errors += ("min_length",)
            if max_length is not None and len(value) > max_length:
                errors += ("max_length",)
            if enum is not None and value not in enum:
                errors += ("enum",)
            return errors
        return validate_string

    if kind in {"integer", "number"}:
        match = (INT if kind == "integer" else NUMBER).fullmatch
        minimum = column.minimum
        maximum = column.maximum

        def validate_number(value):
            if value == "":
                return null_errors
            if not match(value):
                return ("type",)
            try:
                number = Decimal(value)
            except InvalidOperation:
                return ("type",)
            if not number.is_finite():
                return ("type",)
            errors = ()
            if minimum is not None and number < minimum:
                errors += ("min",)
            if maximum is not None and number > maximum:
                errors += ("max",)
            return errors
        return validate_number

    if kind == "boolean":
        def validate_boolean(value):
            if value == "":
                return null_errors
            return () if value in {"true", "false"} else ("type",)
        return validate_boolean

    if kind == "date":
        match = DATE.fullmatch
        parse = dt.date.fromisoformat

        def validate_date(value):
            if value == "":
                return null_errors
            if not match(value):
                return ("type",)
            try:
                parse(value)
            except ValueError:
                return ("type",)
            return ()
        return validate_date

    # Column objects loaded from a contract cannot reach this fallback. Preserve
    # the previous behavior for callers manually creating unknown column kinds.
    return lambda value: null_errors if value == "" else ()


def cell_errors(value, column):
    """Yield symbolic validation errors; never emit the cell value."""
    yield from _compile_validator(column)(value)


@dataclass
class Report:
    max_errors: int
    rows: int = 0
    bad_rows: int = 0
    errors: int = 0
    complete: bool = True
    examples: list[dict] = field(default_factory=list)

    def error(self, code, record, line=None, column=None):
        self.errors += 1
        if len(self.examples) < self.max_errors:
            example = {"code": code, "record": record}
            if line is not None:
                example["line"] = line
            if column is not None:
                example["column"] = column
            self.examples.append(example)

    def as_dict(self):
        return {
            "valid": self.errors == 0 and self.complete,
            "complete": self.complete,
            "rows": self.rows,
            "bad_rows": self.bad_rows,
            "errors": self.errors,
            "examples": self.examples,
            "omitted_errors": self.errors - len(self.examples),
        }


def validate(path, columns, max_errors=20):
    """Stream CSV records. Record 1 is header; line is physical starting line."""
    if type(max_errors) is not int or not 0 <= max_errors <= 1000:
        raise ValueError("max_errors must be between 0 and 1000")
    report = Report(max_errors)
    # csv.field_size_limit is process-global. Restore it even after errors.
    previous = csv.field_size_limit(FIELD_LIMIT)
    try:
        with open(Path(path), "r", encoding="utf-8-sig", newline="", opener=_regular_opener) as stream:
            reader = csv.reader(stream, strict=True)
            record, line = 1, 1
            try:
                try:
                    header = next(reader)
                except StopIteration:
                    report.error("missing_header", record, line)
                    report.complete = False
                    return report
                if header != [column.name for column in columns]:
                    report.error("header_mismatch", record, line)
                    report.complete = False
                    return report
                validators = tuple(_compile_validator(column) for column in columns)
                while True:
                    record = report.rows + 2
                    line = reader.line_num + 1
                    try:
                        row = next(reader)
                    except StopIteration:
                        break
                    report.rows += 1
                    before = report.errors
                    if len(row) != len(columns):
                        report.error("row_width", record, line)
                    else:
                        for i, (value, validator) in enumerate(zip(row, validators), 1):
                            codes = validator(value)
                            if codes:
                                if report.errors >= report.max_errors:
                                    report.errors += len(codes)
                                else:
                                    for code in codes:
                                        report.error(code, record, line, i)
                    if report.errors > before:
                        report.bad_rows += 1
            except csv.Error:
                report.error("csv_parse", record, line)
                report.complete = False
            except UnicodeError:
                # TextIO may decode a buffered chunk before consuming a record.
                report.error("encoding", None)
                report.complete = False
    finally:
        csv.field_size_limit(previous)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("contract", help="JSON contract file")
    parser.add_argument("csv", help="CSV file")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--json", action="store_true", help="print JSON report")
    parser.add_argument("--max-errors", type=int, default=20, help="retain 0–1000 error examples")
    args = parser.parse_args(argv)
    if not 0 <= args.max_errors <= 1000:
        parser.error("--max-errors must be between 0 and 1000")
    try:
        columns = load_contract(args.contract)
        report = validate(args.csv, columns, args.max_errors)
    except ContractError as exc:
        parser.exit(2, f"Invalid contract: {exc}\n")
    except (OSError, ValueError):
        parser.exit(2, "Unable to read input file.\n")
    result = report.as_dict()
    if args.json:
        print(json.dumps(result))
    else:
        print(
            f"{'PASS' if result['valid'] else 'FAIL'}: {report.rows} data rows, "
            f"{report.bad_rows} invalid rows, {report.errors} errors "
            f"({'complete' if report.complete else 'incomplete'})"
        )
        for example in report.examples:
            print(" ".join(f"{key}={value}" for key, value in example.items()))
        if result["omitted_errors"]:
            print(f"{result['omitted_errors']} additional errors omitted")
    return 0 if result["valid"] else 1
