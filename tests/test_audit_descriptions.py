import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class DescriptionAuditTests(unittest.TestCase):
    def test_strict_exit_keeps_coverage_gaps_in_csv(self):
        cases = [
            ({}, "", 1),
            ({"low_resource": True}, "", 0),
            ({"low_resource": True}, "Short text", 1),
            ({"record_type": "sound_class"}, "", 0),
            ({"record_type": "sound_class"}, "Short text", 0),
        ]
        with tempfile.TemporaryDirectory() as directory:
            metadata = Path(directory) / "metadata.json"
            report = Path(directory) / "coverage.csv"
            for fields, text, expected in cases:
                with self.subTest(fields=fields, text=text):
                    metadata.write_text(json.dumps([{
                        "scientific_name": "Example",
                        "descriptions": {"en": text},
                        **fields,
                    }]), encoding="utf-8")
                    result = subprocess.run(
                        [sys.executable, "-m", "utils.audit_descriptions",
                         str(metadata), "--output", str(report), "--strict"],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, expected, result.stderr)
                    with report.open(encoding="utf-8", newline="") as f:
                        self.assertEqual([row["status"] for row in csv.DictReader(f)],
                                         ["short_en" if text else "missing_en"])
