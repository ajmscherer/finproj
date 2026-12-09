# finproj - inflation path and indexed cash flows
# Copyright (C) 2025-2026 Alex Scherer

import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from inflation import (  # noqa: E402
    IndexedSeries,
    InflationParams,
    apply_levels,
    inflation_innovations,
    pi_path,
    scaled_flows,
)
from inv_proj_runner import (  # noqa: E402
    SimulationConfig,
    run_simulation,
    run_simulation_python,
    sync_config_with_catalog,
)
from rust_engine import _pack_spec, _share_indexed, prepare_flows, rust_engine_available  # noqa: E402
from viva_adapter import HAS_VIVA, IndexedFlow, VivaFlowEngine  # noqa: E402


def _quiet(config: SimulationConfig) -> SimulationConfig:
    config.nb_projections = 4
    config.max_year = 4
    config.initial_capital = "100k"
    config.contributions = "0"
    config.withdrawals = "0"
    config.cash_buffer = "0"
    config.rng_seed = 7
    sync_config_with_catalog(config)
    return config


def _endings(result) -> list[float]:
    year = max(result.nav_fan.values_by_year)
    return list(result.nav_fan.values_by_year[year])


@unittest.skipUnless(HAS_VIVA, "viva is not installed")
class VivaSplitTest(unittest.TestCase):
    def test_rising_is_settled_and_inflation_is_indexed(self) -> None:
        engine = VivaFlowEngine.build(
            "flow: rent, -1000 per year, for 3 years, rising 10% per year\n"
            "flow: pension, 1000 per year, for 3 years, with inflation\n",
            start_year=2026,
            horizon_years=3,
        )
        drawn = engine.draw_flows(seed=1)
        self.assertAlmostEqual(drawn.flows[0], -1000.0)
        self.assertAlmostEqual(drawn.flows[1], -1100.0)
        self.assertAlmostEqual(drawn.flows[2], -1210.0)
        self.assertEqual(len(drawn.indexed), 1)
        series = drawn.indexed[0]
        self.assertEqual(series.name, "pension")
        self.assertEqual(series.start_index, 0)
        self.assertEqual(series.bases, (1000.0, 1000.0, 1000.0))
        self.assertEqual(drawn.audit["pension"], [1000.0, 1000.0, 1000.0])

    def test_flat_program_has_no_indexed_series(self) -> None:
        engine = VivaFlowEngine.build(
            "flow: savings, 5000 per year, for 3 years\n",
            start_year=2026,
            horizon_years=3,
        )
        drawn = engine.draw_flows(seed=1)
        self.assertEqual(drawn.indexed, ())
        self.assertEqual(drawn.flows, [5000.0, 5000.0, 5000.0])


class IndexedLayoutTest(unittest.TestCase):
    def test_a_path_without_the_flow_keeps_a_zero_series(self) -> None:
        pension = IndexedFlow("pension", 0, (1000.0, 1000.0, 1000.0, 1000.0))
        later = IndexedFlow("pension", 2, (0.0, 0.0, 800.0, 800.0))
        shared = _share_indexed([[pension], [], [later]])
        self.assertEqual([len(row) for row in shared], [2, 2, 2])
        self.assertEqual(shared[1][0].bases, (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(shared[1][1].bases, (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(shared[2][0].bases, (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(shared[2][1].bases, (0.0, 0.0, 800.0, 800.0))
        config = _quiet(SimulationConfig())
        config.nb_projections = 3
        config.inflation = InflationParams(mu=2.5, sigma=0.0, phi=0.0)
        config.indexed_series = shared
        flows = [[0.0, 0.0, 0.0, 0.0] for _ in range(3)]
        spec = _pack_spec(config, flows, None, projection_count=3)
        self.assertTrue(spec.startswith(b"FPR2"))


class LevelTest(unittest.TestCase):
    def test_constant_rate_compounds_after_the_first_year(self) -> None:
        series = IndexedSeries("pension", 0, (1000.0, 1000.0, 1000.0))
        grown = apply_levels([0.0, 0.0, 0.0], [series], [10.0, 10.0, 10.0], 10.0)
        self.assertAlmostEqual(grown[0], 1000.0)
        self.assertAlmostEqual(grown[1], 1100.0)
        self.assertAlmostEqual(grown[2], 1210.0)

    def test_pi_path_stays_on_mu_without_shocks(self) -> None:
        self.assertEqual(pi_path(2.5, 0.0, 0.4, [0.3, -0.2, 0.1]), [2.5, 2.5, 2.5])

    def test_average_of_pi_across_paths_sits_on_mu(self) -> None:
        params = InflationParams(mu=2.5, sigma=1.5, phi=0.3)
        values: list[float] = []
        for projection_id in range(1, 401):
            shocks = inflation_innovations(
                params,
                years=20,
                rng_seed=11,
                projection_id=projection_id,
                asset_ids=["stocks"],
                asset_correlation={},
            )
            values.extend(pi_path(params.mu, params.sigma, params.phi, shocks))
        self.assertAlmostEqual(sum(values) / len(values), params.mu, delta=0.15)

    def test_uncorrelated_sigma_leaves_the_asset_stream_alone(self) -> None:
        params = InflationParams(mu=2.0, sigma=1.0, phi=0.0)
        settled = [0.0, 0.0]
        one = scaled_flows(
            settled,
            [],
            params,
            rng_seed=3,
            projection_id=1,
            asset_ids=["stocks", "bonds"],
            asset_correlation={},
        )
        self.assertEqual(one, settled)
        master = random.Random(__import__("inv_proj").mix_seed(3, 1, 1))
        first = master.gauss(0, 1)
        again = random.Random(__import__("inv_proj").mix_seed(3, 1, 1))
        self.assertEqual(again.gauss(0, 1), first)


@unittest.skipUnless(rust_engine_available() and HAS_VIVA, "rust engine or viva missing")
class EngineInflationTest(unittest.TestCase):
    def test_old_schedule_still_packs_fpr1(self) -> None:
        config = _quiet(SimulationConfig())
        flows = prepare_flows(config)
        spec = _pack_spec(config, flows, None, projection_count=config.nb_projections)
        self.assertTrue(spec.startswith(b"FPR1"))

    def test_sigma_zero_matches_python_and_constant_growth(self) -> None:
        config = _quiet(SimulationConfig())
        config.viva_source = "flow: pension, 1000 per year, for 4 years, with inflation"
        config.inflation = InflationParams(mu=10.0, sigma=0.0, phi=0.0)
        config.risk_param = {
            asset_id: [{"from_year": 1, "rv": "norm", "mu": 0.0, "sigma": 0.0}]
            for asset_id in config.risk_param
        }
        rust = _endings(run_simulation(config))
        python = _endings(run_simulation_python(config))
        for left, right in zip(rust, python):
            self.assertAlmostEqual(left, right, places=6)
        # Cash buffer is zero and returns are zero, so the ending is the grown pension.
        self.assertAlmostEqual(rust[0], 100_000 + 1000 * (1 + 1.1 + 1.21 + 1.331), places=4)

    def test_uncorrelated_volatility_does_not_move_asset_endings(self) -> None:
        plain = _quiet(SimulationConfig())
        plain.viva_source = "flow: pension, 1000 per year, for 4 years"
        noisy = _quiet(SimulationConfig())
        noisy.viva_source = "flow: pension, 1000 per year, for 4 years"
        noisy.inflation = InflationParams(mu=2.0, sigma=3.0, phi=0.5)
        plain_end = _endings(run_simulation(plain))
        noisy_end = _endings(run_simulation(noisy))
        for left, right in zip(plain_end, noisy_end):
            self.assertAlmostEqual(left, right, places=4)

    def test_correlation_moves_the_asset_endings(self) -> None:
        plain = _quiet(SimulationConfig())
        plain.nb_projections = 1
        plain.viva_source = "flow: none, 0 per year, for 4 years"
        linked = _quiet(SimulationConfig())
        linked.nb_projections = 1
        linked.viva_source = "flow: none, 0 per year, for 4 years"
        stocks = "stocks" if "stocks" in linked.risk_param else next(iter(linked.risk_param))
        linked.inflation = InflationParams(
            mu=2.0,
            sigma=8.0,
            phi=0.0,
            correlations={stocks: 0.9},
        )
        plain_end = _endings(run_simulation(plain))[0]
        linked_rust = _endings(run_simulation(linked))[0]
        linked_python = _endings(run_simulation_python(linked))[0]
        self.assertNotAlmostEqual(plain_end, linked_rust, places=2)
        self.assertAlmostEqual(linked_rust, linked_python, places=4)

    def test_memory_free_draw_is_not_stuck_on_mu(self) -> None:
        params = InflationParams(mu=2.0, sigma=1.5, phi=0.0)
        path = pi_path(
            params.mu,
            params.sigma,
            params.phi,
            [0.5, -0.25, 0.0, 1.0],
        )
        self.assertEqual(path[0], 2.0 + 1.5 * 0.5)
        self.assertNotEqual(path[1], path[0])


if __name__ == "__main__":
    unittest.main()
