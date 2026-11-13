# finproj - 1+r is floored at zero for each asset class
# Copyright (C) 2025-2026 Alex Scherer
#
# Licensed under the GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later).
# Commercial licensing is also available; see LICENSE and COMMERCIAL-LICENSE.md.
#
# Run from project root with: python3 -m unittest tests.test_return_floor -v

from __future__ import annotations

import copy
import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from inv_proj import Portfolio
from inv_proj_runner import default_config, run_simulation_python
from rust_engine import run_simulation_rust, rust_engine_available


def close(left: float, right: float) -> bool:
    return abs(left - right) <= max(1e-6, 1e-9 * abs(left))


def load_csv(path: Path) -> dict[tuple[str, str, str], float]:
    with path.open(newline="", encoding="utf-8") as handle:
        return {
            (row["period"], row["variable"], row["risk"]): float(row["value"])
            for row in csv.DictReader(handle)
        }


def wipeout_config(tmp: str, mu_percent: float):
    config = default_config()
    config.max_year = 1
    config.nb_projections = 1
    config.rng_seed = 1
    config.initial_capital = "1000000"
    config.cash_buffer = "0"
    config.contributions = "0"
    config.withdrawals = "0"
    config.contributions_to_period = 1
    config.withdrawals_to_period = 1
    config.viva_source = None
    config.risk_mix = {"crypto": 100.0}
    config.risk_correlation = {}
    config.output_dir = Path(tmp)
    config.asset_catalog.set_rebalance("crypto", False)
    for segments in config.risk_param.values():
        for segment in segments:
            segment["mu"] = 0.0
            segment["sigma"] = 0.0
    config.risk_param["crypto"][0]["mu"] = mu_percent
    return config


class ApplyReturnsFloorTest(unittest.TestCase):
    def test_wipeout_zeros_the_sleeve(self) -> None:
        ptf = Portfolio.create(100_000.0, {"crypto": 1.0})
        ptf.applyReturns({"crypto": -1.10})
        self.assertEqual(ptf.lines["crypto"], 0.0)

    def test_loss_above_wipeout_is_kept(self) -> None:
        ptf = Portfolio.create(100_000.0, {"crypto": 1.0})
        ptf.applyReturns({"crypto": -0.5})
        self.assertEqual(ptf.lines["crypto"], 50_000.0)

    def test_gain_is_kept(self) -> None:
        ptf = Portfolio.create(100_000.0, {"crypto": 1.0})
        ptf.applyReturns({"crypto": 0.1})
        self.assertAlmostEqual(ptf.lines["crypto"], 110_000.0, places=9)


class EngineReturnFloorTest(unittest.TestCase):
    def setUp(self) -> None:
        if not rust_engine_available():
            self.skipTest("libfinproj_engine is not available")

    def _compare_csv(self, mu_percent: float, expected_return: float, expected_nav: float) -> None:
        with tempfile.TemporaryDirectory() as tmp_py, tempfile.TemporaryDirectory() as tmp_rs:
            python_config = wipeout_config(tmp_py, mu_percent)
            python_result = run_simulation_python(python_config)
            rust_config = wipeout_config(tmp_rs, mu_percent)
            rust_result = run_simulation_rust(rust_config, write_outputs=True)
            python_rows = load_csv(Path(tmp_py) / "output.csv")
            rust_rows = load_csv(Path(tmp_rs) / "output.csv")

        self.assertTrue(close(python_rows[("1", "returns", "Crypto")], expected_return))
        self.assertTrue(close(python_rows[("1", "ptf3", "Crypto")], expected_nav))
        self.assertTrue(close(python_result.nav_fan.values_by_year[1][0], expected_nav))
        for key, value in python_rows.items():
            self.assertIn(key, rust_rows, msg=str(key))
            self.assertTrue(close(value, rust_rows[key]), msg=f"{key}: {value} vs {rust_rows[key]}")
        self.assertTrue(
            close(
                python_result.nav_fan.values_by_year[1][0],
                rust_result.nav_fan.values_by_year[1][0],
            )
        )

    def test_certain_wipeout_zeros_the_sleeve_in_both_engines(self) -> None:
        # Unclamped -110% would take 1M to -100k. The floor leaves 0.
        self._compare_csv(-110.0, -1.0, 0.0)

    def test_exact_minus_one_zeros_the_sleeve(self) -> None:
        self._compare_csv(-100.0, -1.0, 0.0)

    def test_loss_above_wipeout_compounds(self) -> None:
        self._compare_csv(-50.0, -0.5, 500_000.0)

    def test_high_vol_paths_never_go_negative(self) -> None:
        config = default_config()
        config.max_year = 8
        config.nb_projections = 200
        config.rng_seed = 3
        config.cash_buffer = "0"
        config.contributions = "0"
        config.withdrawals = "0"
        config.contributions_to_period = 8
        config.withdrawals_to_period = 8
        config.viva_source = None
        config.risk_mix = {"crypto": 100.0}
        config.risk_correlation = {}
        config.asset_catalog.set_rebalance("crypto", False)
        for segments in config.risk_param.values():
            for segment in segments:
                segment["mu"] = 0.0
                segment["sigma"] = 0.0
        config.risk_param["crypto"][0]["mu"] = 18.0
        config.risk_param["crypto"][0]["sigma"] = 55.0

        with tempfile.TemporaryDirectory() as tmp_py, tempfile.TemporaryDirectory() as tmp_rs:
            python_config = copy.deepcopy(config)
            python_config.output_dir = Path(tmp_py)
            python_result = run_simulation_python(python_config)
            rust_config = copy.deepcopy(config)
            rust_config.output_dir = Path(tmp_rs)
            rust_result = run_simulation_rust(rust_config, write_outputs=True)

            def load_all(path: Path) -> list[dict[str, str]]:
                with path.open(newline="", encoding="utf-8") as handle:
                    return list(csv.DictReader(handle))

            python_rows = load_all(Path(tmp_py) / "output.csv")
            rust_rows = {
                (row["simulation"], row["period"], row["variable"], row["risk"]): float(row["value"])
                for row in load_all(Path(tmp_rs) / "output.csv")
            }

        returns = [
            float(row["value"])
            for row in python_rows
            if row["variable"] == "returns" and row["risk"] == "Crypto"
        ]
        holdings = [
            float(row["value"])
            for row in python_rows
            if row["variable"] == "ptf3" and row["risk"] == "Crypto"
        ]
        self.assertGreater(len(returns), 0)
        self.assertTrue(
            any(value <= -0.999 for value in returns),
            msg="sigma 55 should hit the floor on this seed",
        )
        self.assertTrue(all(value >= -1.0 - 1e-12 for value in returns))
        self.assertTrue(all(value >= -1e-9 for value in holdings))
        for year, values in python_result.nav_fan.values_by_year.items():
            for index, nav in enumerate(values):
                self.assertGreaterEqual(nav, -1e-9, msg=f"year {year} path {index}")
                self.assertTrue(close(nav, rust_result.nav_fan.values_by_year[year][index]))
        for row in python_rows:
            key = (row["simulation"], row["period"], row["variable"], row["risk"])
            self.assertIn(key, rust_rows, msg=str(key))
            self.assertTrue(
                close(float(row["value"]), rust_rows[key]),
                msg=f"{key}: {row['value']} vs {rust_rows[key]}",
            )


if __name__ == "__main__":
    unittest.main()
