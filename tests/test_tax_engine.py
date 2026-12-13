# finproj - tax segments through the Python and Rust engines
# Copyright (C) 2025-2026 Alex Scherer
#
# Licensed under the GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later).
# Commercial licensing is also available; see LICENSE and COMMERCIAL-LICENSE.md.
#
# Run from project root with: python3 -m unittest tests.test_tax_engine -v

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from inv_proj import CSV_Observer, Projection, Risk
from inv_proj_runner import default_config, sync_config_with_catalog, validate_allocation, validate_correlation
from rust_engine import run_simulation_rust, rust_engine_available
from tax_books import TaxInput


def load_csv(path: Path) -> dict[tuple[str, str, str], float]:
    with path.open(newline="", encoding="utf-8") as handle:
        return {
            (row["period"], row["variable"], row["risk"]): float(row["value"])
            for row in csv.DictReader(handle)
        }


def close(left: float, right: float) -> bool:
    return abs(left - right) <= max(1e-4, 1e-8 * max(abs(left), abs(right)))


def quiet_config(tmp: str):
    config = default_config()
    config.max_year = 2
    config.nb_projections = 1
    config.rng_seed = 1
    config.initial_capital = "1000000"
    config.cash_buffer = "100000"
    config.contributions = "0"
    config.withdrawals = "40000"
    config.contributions_to_period = 2
    config.withdrawals_to_period = 2
    config.viva_source = None
    config.risk_mix = {"bonds": 50.0, "stocks": 50.0}
    config.risk_correlation = {}
    config.output_dir = Path(tmp)
    for segments in config.risk_param.values():
        for segment in segments:
            segment["mu"] = 0.0
            segment["sigma"] = 0.0
    config.risk_param["bonds"][0]["mu"] = 4.0
    config.risk_param["stocks"][0]["mu"] = 0.0
    return config


def run_python(config, flows: list[float]) -> None:
    sync_config_with_catalog(config)
    config.asset_catalog.validate()
    validate_allocation(config.risk_mix, config.asset_catalog)
    validate_correlation(config.risk_param, config.risk_correlation)
    config.output_dir.mkdir(parents=True, exist_ok=True)
    distributions = Risk.buildRisks(
        config.risk_param,
        max_year=config.max_year,
        asset_names=config.asset_catalog.name_map(),
    )
    simulation = Projection(
        initial_capital=config.initial_capital,
        flows=flows,
        cashBuffer=config.cash_buffer,
        risk_mix=config.risk_mix,
        risk_distrib=distributions,
        nb_years=config.max_year,
        nb_projections=config.nb_projections,
        asset_catalog=config.asset_catalog,
        correlations=config.risk_correlation,
        rng_seed=config.rng_seed,
        tax=config.tax,
    )
    simulation.registerObserver(CSV_Observer(str(config.output_dir / "output.csv")))
    simulation.run(1)


class TaxEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        if not rust_engine_available():
            self.skipTest("libfinproj_engine is not available")

    def test_split_book_matches_across_engines(self) -> None:
        tax = TaxInput(
            ordinary=0.25,
            gains=0.15,
            yields={"bonds": 0.04, "stocks": 0.015},
            shares={"bonds": (0.2, 0.8, 0.0), "stocks": (0.8, 0.0, 0.2)},
            basis_ratio={"stocks": 0.7},
        )
        with tempfile.TemporaryDirectory() as tmp_py, tempfile.TemporaryDirectory() as tmp_rs:
            python_config = quiet_config(tmp_py)
            python_config.tax = tax
            rust_config = quiet_config(tmp_rs)
            rust_config.tax = tax
            flows = [-40000.0, -40000.0]
            run_python(python_config, flows)
            run_simulation_rust(rust_config, write_outputs=True, flows=flows)
            python_rows = load_csv(Path(tmp_py) / "output.csv")
            rust_rows = load_csv(Path(tmp_rs) / "output.csv")
        self.assertEqual(set(python_rows), set(rust_rows))
        for key, value in python_rows.items():
            self.assertTrue(close(value, rust_rows[key]), msg=f"{key}: {value} vs {rust_rows[key]}")
        self.assertGreater(python_rows[("1", "tax", "")], 0.0)
        self.assertGreater(python_rows[("1", "withdrawals", "")], 40000.0)

    def test_zero_rate_taxable_book_matches_the_untaxed_year(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_plain, tempfile.TemporaryDirectory() as tmp_tax:
            plain = quiet_config(tmp_plain)
            taxed = quiet_config(tmp_tax)
            taxed.tax = TaxInput(basis_ratio={"stocks": 0.4})
            flows = [-40000.0, -40000.0]
            run_python(plain, flows)
            run_python(taxed, flows)
            plain_rows = load_csv(Path(tmp_plain) / "output.csv")
            taxed_rows = load_csv(Path(tmp_tax) / "output.csv")
        for key, value in plain_rows.items():
            self.assertIn(key, taxed_rows, msg=str(key))
            self.assertTrue(close(value, taxed_rows[key]), msg=f"{key}: {value} vs {taxed_rows[key]}")
        self.assertTrue(close(taxed_rows[("1", "tax", "")], 0.0))
        self.assertTrue(close(taxed_rows[("2", "yieldTax", "")], 0.0))


if __name__ == "__main__":
    unittest.main()
