# finproj - tests for VivaFlowEngine
# Copyright (C) 2025-2026 Alex Scherer

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from viva_adapter import HAS_VIVA, FlowStructure, VivaFlowEngine
from viva_summary import try_summarize_viva_source

_VIVA_PROGRAM = (
    "flow: savings, 5000 per year, for 3 years\n"
    "flow: draw, -2000 per year, from year 2, for 2 years"
)


@unittest.skipUnless(HAS_VIVA, "viva is not installed")
class VivaFlowEngineTest(unittest.TestCase):
    def test_draw_flows_seed_1(self):
        engine = VivaFlowEngine.build(
            _VIVA_PROGRAM,
            start_year=2025,
            horizon_years=5,
        )
        result = engine.draw_flows(seed=1)

        self.assertIsInstance(result, FlowStructure)
        self.assertEqual(result.flows, [5000.0, 3000.0, 3000.0, 0, 0])
        self.assertEqual(
            result.audit,
            {
                "savings": [5000.0, 5000.0, 5000.0, 0, 0],
                "draw": [0, -2000.0, -2000.0, 0, 0],
            },
        )
        self.assertEqual(list(result.audit), ["savings", "draw"])
        self.assertEqual(result.start_year, 2025)
        self.assertEqual(result.horizon_years, 5)
    def test_quoted_and_bracketed_names_are_one_name(self):
        source = """
        life: "José María", man, born 1960
        event: "mariage", year 2030, probability 100%
        flow: gift, 10k, upon [mariage]
        flow: pension, 1k per year, until "José María"'s death
        """
        summary, error = try_summarize_viva_source(source)
        self.assertIsNone(error)
        self.assertIsNotNone(summary)
        if summary is None:
            return
        self.assertIn("José María", summary.lives[0])
        self.assertIn("mariage", summary.events[0])
        self.assertIn("gift", summary.flows[0])
        engine = VivaFlowEngine.build(source, start_year=2026, horizon_years=10)
        result = engine.draw_flows(seed=1)
        self.assertEqual(result.audit["gift"][4], 10000.0)
        self.assertNotIn('"', summary.lives[0])

    def test_summarize_julian_example(self):
        summary, error = try_summarize_viva_source(
            "life: Julian, man, born 2000\n"
            "event: wedding, year 2030, probability 50%\n"
            "flow: party, -100k, upon wedding\n"
            "flow: insurance_premium, -2k per year, until Julian's death\n"
            "flow: insurance, 1 million, upon Julian's death\n"
        )
        self.assertIsNone(error)
        if summary is not None:
            self.assertEqual(len(summary.lives), 1)
            self.assertEqual(len(summary.events), 1)
            self.assertEqual(len(summary.flows), 3)
            self.assertIn("Julian", summary.lives[0])
            self.assertIn("wedding", summary.events[0])
            self.assertIn("party", summary.flows[0])

    def test_earliest_and_latest_become_yearly_amounts(self):
        source = """
        event: sale, year 2030
        event: ipo, year 2034
        flow: bonus, 10k, upon earliest of sale and ipo
        flow: phase, 1k per year, from latest of sale and year 2032, until year 2034
        """
        engine = VivaFlowEngine.build(source, start_year=2028, horizon_years=8)
        result = engine.draw_flows(seed=1)
        self.assertEqual(
            result.flows,
            [0.0, 0.0, 10000.0, 0.0, 1000.0, 1000.0, 1000.0, 0.0],
        )
        self.assertEqual(result.audit["bonus"], [0.0, 0.0, 10000.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        self.assertEqual(result.audit["phase"], [0.0, 0.0, 0.0, 0.0, 1000.0, 1000.0, 1000.0, 0.0])

    def test_latest_of_death_is_stable_and_ends_a_flow(self):
        source = """
        life: Paul, man, born 1980
        event: sale, year 2030
        flow: cover, 2k per year, from year 2028, until earliest of sale and Paul.death
        flow: payout, 50k, upon latest of (sale, Paul.death)
        """
        engine = VivaFlowEngine.build(source, start_year=2026, horizon_years=80)
        first = engine.draw_flows(seed=1)
        second = engine.draw_flows(seed=1)
        self.assertEqual(first.flows, second.flows)
        payout_years = [index for index, value in enumerate(first.audit["payout"]) if value]
        self.assertEqual(len(payout_years), 1)
        cover_years = [index for index, value in enumerate(first.audit["cover"]) if value]
        self.assertTrue(all(year <= payout_years[0] for year in cover_years))

    def test_summary_prints_earliest_and_latest(self):
        summary, error = try_summarize_viva_source(
            "life: John, man, born 1970\n"
            "life: Lucy, woman, born 1972\n"
            "event: wedding, year 2030\n"
            "event: move, year 2028\n"
            "event: school, 1 years after earliest of wedding and move\n"
            "event: FirstToDie, latest of (John's death, Lucy's death)\n"
            "flow: pension, 40k per year, from latest of wedding and year 2035\n"
        )
        self.assertIsNone(error)
        self.assertIsNotNone(summary)
        if summary is not None:
            text = " ".join(summary.events + summary.flows)
            self.assertIn("earliest of wedding and move", text)
            self.assertIn("latest of John.death and Lucy.death", text)
            self.assertIn("from latest of wedding and year 2035", text)

    def test_country_japan_stays_a_yearly_amount(self):
        source = (
            "life: Aiko, woman, born 1968, country = Japan\n"
            "flow: pension, 1k per year, until Aiko's death\n"
        )
        engine = VivaFlowEngine.build(source, start_year=2026, horizon_years=30)
        first = engine.draw_flows(seed=1)
        second = engine.draw_flows(seed=1)
        self.assertEqual(first.flows, second.flows)
        self.assertEqual(len(first.flows), 30)
        self.assertTrue(any(value == 1000.0 for value in first.flows))
        self.assertTrue(all(value in (0.0, 1000.0) for value in first.flows))

    def test_smoking_does_not_silently_use_the_population_table(self):
        source = (
            "life: Pat, man, born 1968, smoking = smoker\n"
            "flow: pension, 1k per year, until Pat's death\n"
        )
        with self.assertRaises(ValueError) as caught:
            VivaFlowEngine.build(source, start_year=2026, horizon_years=10)
        message = str(caught.exception)
        self.assertIn("CSO_2017_ultimate_male_smoker", message)
        self.assertIn("will not substitute", message)


if __name__ == "__main__":
    unittest.main()
