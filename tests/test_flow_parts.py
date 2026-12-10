# finproj - tests for the named flow sidecar
# Copyright (C) 2025-2026 Alex Scherer

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from flow_parts import FlowPartsWriter, flat_audit


class FlowPartsTest(unittest.TestCase):
    def test_named_parts_keep_contribution_and_inheritance(self):
        audit = {
            "inheritance": [0.0, 1_000_000.0],
            "withdrawals": [0.0, 0.0],
            "contributions": [50_000.0, 50_000.0],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "flows.csv"
            with FlowPartsWriter(path) as writer:
                writer.add(1, audit)
            rows = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            rows,
            [
                "simulation,period,name,basis,value",
                "1,1,contributions,cash,50000",
                "1,2,contributions,cash,50000",
                "1,2,inheritance,cash,1000000",
            ],
        )
        self.assertEqual(sum(float(row.split(",")[-1]) for row in rows if row.startswith("1,2,")), 1_050_000.0)

    def test_flat_year_keeps_contribution_and_withdrawal(self):
        audit = flat_audit(2, 50_000.0, 1, 2, 20_000.0, 2, 2)
        self.assertEqual(audit["contributions"], [50_000.0, 50_000.0])
        self.assertEqual(audit["withdrawals"], [0.0, -20_000.0])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "flows.csv"
            with FlowPartsWriter(path) as writer:
                writer.add(3, audit)
            rows = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            rows,
            [
                "simulation,period,name,basis,value",
                "3,1,contributions,cash,50000",
                "3,2,contributions,cash,50000",
                "3,2,withdrawals,cash,-20000",
            ],
        )


    def test_named_parts_keep_a_wealth_fraction(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "flows.csv"
            with FlowPartsWriter(path) as writer:
                writer.add(1, {"contributions": [50_000.0]}, {"spend": [-0.04, 0.0]})
            rows = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            rows,
            [
                "simulation,period,name,basis,value",
                "1,1,contributions,cash,50000",
                "1,1,spend,wealth,-0.04",
            ],
        )
