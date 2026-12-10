# finproj - percentage of opening portfolio value
# Copyright (C) 2025-2026 Alex Scherer

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from inv_proj_runner import default_config, run_simulation_python
from rust_engine import _pack_spec, prepare_flows, run_simulation_rust
from viva_adapter import HAS_VIVA, VivaFlowEngine

SPEND = "flow: retirement_spend, -4% of wealth per year, for 2 years"


def _quiet(config):
    config.initial_capital = "1000000"
    config.cash_buffer = "0"
    config.contributions = "0"
    config.withdrawals = "0"
    config.max_year = 2
    config.nb_projections = 1
    config.rng_seed = 1
    config.risk_mix = {"stocks": 100.0}
    for segments in config.risk_param.values():
        for segment in segments:
            segment["mu"] = 0.0
            segment["sigma"] = 0.0
    return config


@unittest.skipUnless(HAS_VIVA, "viva is not installed")
class WealthFlowTest(unittest.TestCase):
    def test_adapter_keeps_dollars_and_rates_apart(self) -> None:
        engine = VivaFlowEngine.build(
            "flow: save, 40k per year, for 2 years\nflow: fee, -1% of wealth per year, for 2 years",
            start_year=2026,
            horizon_years=2,
        )
        drawn = engine.draw_flows(seed=1)
        self.assertEqual(drawn.flows, [40_000.0, 40_000.0])
        self.assertEqual(drawn.wealth[0].name, "fee")
        self.assertEqual(drawn.wealth[0].rates, (-0.01, -0.01))
        self.assertNotIn("fee", drawn.audit)

    def test_four_percent_compounds_on_the_remaining_portfolio(self) -> None:
        config = _quiet(default_config())
        config.viva_source = SPEND
        with tempfile.TemporaryDirectory() as tmp:
            config.output_dir = Path(tmp)
            python_result = run_simulation_python(copy.deepcopy(config))
            rust_result = run_simulation_rust(copy.deepcopy(config))
            flows = (Path(tmp) / "flows.csv").read_text(encoding="utf-8").splitlines()
            packed = copy.deepcopy(config)
            schedule = prepare_flows(packed)
            spec = _pack_spec(packed, schedule)
        self.assertEqual(python_result.nav_fan.values_by_year[1], [960_000.0])
        self.assertEqual(python_result.nav_fan.values_by_year[2], [921_600.0])
        self.assertEqual(rust_result.nav_fan.values_by_year[1], [960_000.0])
        self.assertEqual(rust_result.nav_fan.values_by_year[2], [921_600.0])
        self.assertIn("1,1,retirement_spend,wealth,-0.04", flows)
        self.assertIn("1,2,retirement_spend,wealth,-0.04", flows)
        self.assertTrue(spec.startswith(b"FPR3"))

    def test_same_year_dollar_flow_uses_the_pre_flow_value(self) -> None:
        config = _quiet(default_config())
        config.contributions = "40k"
        config.contributions_from_period = 1
        config.contributions_to_period = 2
        config.viva_source = SPEND
        with tempfile.TemporaryDirectory() as tmp:
            config.output_dir = Path(tmp)
            result = run_simulation_python(config)
        self.assertEqual(result.nav_fan.values_by_year[1], [1_000_000.0])
        self.assertEqual(result.nav_fan.values_by_year[2], [1_000_000.0])

    def test_non_positive_opening_value_adds_nothing(self) -> None:
        config = _quiet(default_config())
        config.initial_capital = "0"
        config.viva_source = SPEND
        with tempfile.TemporaryDirectory() as tmp:
            config.output_dir = Path(tmp)
            python_result = run_simulation_python(copy.deepcopy(config))
            rust_result = run_simulation_rust(copy.deepcopy(config))
        self.assertEqual(python_result.nav_fan.values_by_year[1], [0.0])
        self.assertEqual(python_result.nav_fan.values_by_year[2], [0.0])
        self.assertEqual(rust_result.nav_fan.values_by_year[1], [0.0])
        self.assertEqual(rust_result.nav_fan.values_by_year[2], [0.0])

    def test_draws_can_differ_and_the_pack_uses_fpr3(self) -> None:
        source = "event: bonus, year 1, probability 50%\nflow: spend, -4% of wealth, upon bonus"
        engine = VivaFlowEngine.build(source, start_year=2026, horizon_years=2)
        seen = set()
        for seed in range(30):
            drawn = engine.draw_flows(seed=seed)
            seen.add(drawn.wealth[0].rates[0] if drawn.wealth else 0.0)
        self.assertIn(-0.04, seen)
        self.assertIn(0.0, seen)

        config = _quiet(default_config())
        config.nb_projections = 4
        config.viva_source = source
        with tempfile.TemporaryDirectory() as tmp:
            config.output_dir = Path(tmp)
            python_result = run_simulation_python(copy.deepcopy(config))
            rust_result = run_simulation_rust(copy.deepcopy(config))
        for year in (1, 2):
            self.assertEqual(
                python_result.nav_fan.values_by_year[year],
                rust_result.nav_fan.values_by_year[year],
            )


if __name__ == "__main__":
    unittest.main()
