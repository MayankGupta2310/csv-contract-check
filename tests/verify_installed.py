"""Smoke-test the installed console script away from source files."""

import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    contract = ROOT / "examples/contract.json"
    with tempfile.TemporaryDirectory() as tmp:
        valid = subprocess.run(
            ["csv-contract-check", "--json", str(contract), str(ROOT / "examples/valid.csv")],
            cwd=tmp, capture_output=True, text=True, check=True,
        )
        assert json.loads(valid.stdout)["valid"]
        invalid = subprocess.run(
            ["csv-contract-check", "--json", str(contract), str(ROOT / "examples/invalid.csv")],
            cwd=tmp, capture_output=True, text=True,
        )
        assert invalid.returncode == 1 and json.loads(invalid.stdout)["errors"] == 3
    print("Installed CLI: valid + invalid smoke checks passed.")


if __name__ == "__main__":
    main()
