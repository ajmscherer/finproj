# finproj - Rust engine matches the Python projection engine
# Copyright (C) 2025-2026 Alex Scherer

from __future__ import annotations

import copy
import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from inv_proj_runner import (
    PythonSimulationJob,
    default_config,
    make_simulation_job,
    run_simulation,
    run_simulation_python,
)
from rust_engine import run_simulation_rust, rust_engine_available


def _close(left: float, right: float) -> bool:
    # Portfolio addition order in Python follows set iteration, so the same
    # seed can move the last bit when PYTHONHASHSEED changes. Stay well inside that.
    return abs(left - right) <= max(1e-6, 1e-9 * abs(left))


class EngineFallbackTest(unittest.TestCase):
    def test_rust_library_is_available_here(self) -> None:
        self.assertTrue(rust_engine_available())

    def test_missing_rust_library_runs_in_python(self) -> None:
        config = default_config()
        config.max_year = 1
        config.nb_projections = 2
        config.rng_seed = 1
        with tempfile.TemporaryDirectory() as tmp, patch(
            "rust_engine.rust_engine_available", return_value=False
        ):
            config.output_dir = Path(tmp)
            job = make_simulation_job(copy.deepcopy(config))
            self.assertIsInstance(job, PythonSimulationJob)
            self.assertEqual(job.engine_name, "Python")
            job.close()
            result = run_simulation(copy.deepcopy(config))
        self.assertEqual(len(result.nav_fan.values_by_year[1]), 2)


class RustEngineMatchTest(unittest.TestCase):
    def _compare(self, config) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            python_config = copy.deepcopy(config)
            python_config.output_dir = Path(tmp)
            python_result = run_simulation_python(python_config)
        rust_result = run_simulation_rust(copy.deepcopy(config))
        for year in range(1, config.max_year + 1):
            python_values = python_result.nav_fan.values_by_year[year]
            rust_values = rust_result.nav_fan.values_by_year[year]
            self.assertEqual(len(python_values), len(rust_values))
            for index, (left, right) in enumerate(zip(python_values, rust_values)):
                self.assertTrue(
                    _close(left, right),
                    msg=f"year {year} projection {index}: {left} vs {right}",
                )

    def test_default_schedule_matches_python(self) -> None:
        config = default_config()
        config.max_year = 6
        config.nb_projections = 8
        config.rng_seed = 1
        self._compare(config)

    def test_contributions_and_withdrawals_match_python(self) -> None:
        config = default_config()
        config.max_year = 6
        config.nb_projections = 5
        config.rng_seed = 7
        config.contributions = "40k"
        config.contributions_from_period = 2
        config.contributions_to_period = 4
        config.withdrawals = "10k"
        config.withdrawals_from_period = 1
        config.withdrawals_to_period = 3
        self._compare(config)

    def test_return_segments_match_python(self) -> None:
        config = default_config()
        config.max_year = 6
        config.nb_projections = 4
        config.rng_seed = 3
        config.risk_param["stocks"] = [
            {"from_year": 1, "rv": "norm", "mu": 6.5, "sigma": 20.0},
            {"from_year": 4, "rv": "norm", "mu": 1.0, "sigma": 5.0},
        ]
        self._compare(config)

    def test_custom_viva_source_matches_python(self) -> None:
        config = default_config()
        config.max_year = 5
        config.nb_projections = 4
        config.rng_seed = 4
        config.viva_source = "flow: bonus, 5k per year, from year 1, to year 3"
        self._compare(config)

    def test_earliest_latest_matches_python(self) -> None:
        config = default_config()
        config.max_year = 8
        config.nb_projections = 4
        config.rng_seed = 11
        config.contributions = "0"
        config.withdrawals = "0"
        config.viva_source = (
            "life: Paul, man, born 1980\n"
            "life: Ada, woman, born 1984\n"
            "event: sale, year 2030, probability 70%\n"
            "flow: bonus, 10k, upon earliest of sale and Paul.death\n"
            "flow: pension, 5k per year, from latest of (sale, year 3), "
            "until earliest of Paul.death and Ada.death\n"
        )
        self._compare(config)

    def test_output_csv_matches_python(self) -> None:
        config = default_config()
        config.max_year = 3
        config.nb_projections = 2
        config.rng_seed = 1
        with tempfile.TemporaryDirectory() as tmp_py, tempfile.TemporaryDirectory() as tmp_rs:
            python_config = copy.deepcopy(config)
            python_config.output_dir = Path(tmp_py)
            run_simulation_python(python_config)
            rust_config = copy.deepcopy(config)
            rust_config.output_dir = Path(tmp_rs)
            run_simulation_rust(rust_config, write_outputs=True)

            def load(path: Path) -> list[dict[str, str]]:
                with path.open(newline="", encoding="utf-8") as handle:
                    return list(csv.DictReader(handle))

            python_rows = load(Path(tmp_py) / "output.csv")
            rust_rows = {
                (row["simulation"], row["period"], row["variable"], row["risk"]): float(row["value"])
                for row in load(Path(tmp_rs) / "output.csv")
            }
            self.assertTrue((Path(tmp_rs) / "audit.txt").is_file())
        self.assertGreater(len(python_rows), 0)
        for row in python_rows:
            key = (row["simulation"], row["period"], row["variable"], row["risk"])
            self.assertIn(key, rust_rows, msg=str(key))
            self.assertTrue(
                _close(float(row["value"]), rust_rows[key]),
                msg=f"{key}: {row['value']} vs {rust_rows[key]}",
            )

    def test_batched_slices_match_a_full_run(self) -> None:
        from inv_proj_runner import SimulationJob

        config = default_config()
        config.max_year = 3
        config.nb_projections = 5
        config.rng_seed = 3
        config.viva_source = "flow: bonus, 5k per year, from year 1, to year 3"
        with tempfile.TemporaryDirectory() as tmp:
            config.output_dir = Path(tmp)
            full = run_simulation_rust(copy.deepcopy(config))
            job = SimulationJob(copy.deepcopy(config))
            seen: list[tuple[int, int]] = []

            def on_progress(current: int, total: int, fan) -> None:
                seen.append((current, total))

            while job.run_batch(2, on_progress) != "done":
                pass
            job.close()
            self.assertEqual(seen, [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)])
            for year in range(1, config.max_year + 1):
                self.assertEqual(
                    job.nav_fan.values_by_year[year],
                    full.nav_fan.values_by_year[year],
                )

    def test_rebalance_off_keeps_balance_and_still_applies_return(self) -> None:
        """A holding left out of rebalance keeps its drifted dollars and still earns its mu."""
        config = default_config()
        config.max_year = 2
        config.nb_projections = 1
        config.rng_seed = 1
        config.initial_capital = "1000000"
        config.cash_buffer = "0"
        config.contributions = "0"
        config.withdrawals = "0"
        config.contributions_to_period = 2
        config.withdrawals_to_period = 2
        config.risk_mix = {"stocks": 50.0, "bonds": 50.0}
        config.asset_catalog.set_rebalance("stocks", False)
        for segments in config.risk_param.values():
            for segment in segments:
                segment["mu"] = 0.0
                segment["sigma"] = 0.0
        config.risk_param["stocks"][0]["mu"] = 10.0

        with tempfile.TemporaryDirectory() as tmp_py, tempfile.TemporaryDirectory() as tmp_rs:
            python_config = copy.deepcopy(config)
            python_config.output_dir = Path(tmp_py)
            python_result = run_simulation_python(python_config)
            rust_config = copy.deepcopy(config)
            rust_config.output_dir = Path(tmp_rs)
            rust_result = run_simulation_rust(rust_config, write_outputs=True)

            def load(path: Path) -> dict[tuple[str, str, str], float]:
                with path.open(newline="", encoding="utf-8") as handle:
                    return {
                        (row["period"], row["variable"], row["risk"]): float(row["value"])
                        for row in csv.DictReader(handle)
                    }

            python_rows = load(Path(tmp_py) / "output.csv")
            rust_rows = load(Path(tmp_rs) / "output.csv")

        # Year 1 starts 500/500. Stocks earn 10% and are not pulled back, so year 2
        # applies that same 10% to 550_000 rather than to a reset 525_000.
        self.assertTrue(_close(python_rows[("2", "ptf2", "Stocks")], 550_000.0))
        self.assertTrue(_close(python_rows[("2", "ptf3", "Stocks")], 605_000.0))
        self.assertTrue(_close(python_rows[("2", "returns", "Stocks")], 0.1))
        self.assertTrue(_close(python_rows[("2", "ptf5", "Stocks")], 605_000.0))
        self.assertTrue(_close(python_rows[("2", "ptf5", "Bonds")], 500_000.0))
        for key, value in python_rows.items():
            self.assertIn(key, rust_rows, msg=str(key))
            self.assertTrue(_close(value, rust_rows[key]), msg=f"{key}: {value} vs {rust_rows[key]}")
        self.assertTrue(_close(python_result.nav_fan.values_by_year[2][0], 1_105_000.0))
        self.assertTrue(
            _close(
                python_result.nav_fan.values_by_year[2][0],
                rust_result.nav_fan.values_by_year[2][0],
            )
        )

    def test_rust_prefix_matches_longer_run(self) -> None:
        short = default_config()
        short.max_year = 4
        short.nb_projections = 4
        short.rng_seed = 9
        long = copy.deepcopy(short)
        long.nb_projections = 11
        short_result = run_simulation_rust(short)
        long_result = run_simulation_rust(long)
        for year, values in short_result.nav_fan.values_by_year.items():
            self.assertEqual(values, long_result.nav_fan.values_by_year[year][:4])

    def test_rust_progress_callback_counts_each_projection(self) -> None:
        config = default_config()
        config.max_year = 2
        config.nb_projections = 6
        config.rng_seed = 4
        seen: list[tuple[int, int]] = []

        def on_progress(current: int, total: int) -> None:
            seen.append((current, total))

        run_simulation_rust(copy.deepcopy(config), progress_callback=on_progress)
        self.assertEqual(seen, [(index, 6) for index in range(1, 7)])


if __name__ == "__main__":
    unittest.main()
