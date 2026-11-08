# finproj - shared-shock candidate scoring and genetic mix search
# Copyright (C) 2026 Alex Scherer

from __future__ import annotations

import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from goal_seek import (
    MixSpace,
    distinct_peaks,
    evaluate,
    mean_over_std,
    mix_space_for,
    normalize_tenths,
    p10_floor,
    percentile,
    seek,
    softmax,
)
from inv_proj_runner import default_config
from rust_engine import (
    _call_engine,
    _pack_spec,
    prepare_flows,
    rust_engine_available,
    score_candidates,
)


def tiny_config(tmp: str):
    config = default_config()
    config.max_year = 5
    config.nb_projections = 12
    config.rng_seed = 11
    config.output_dir = Path(tmp)
    config.contributions = "0"
    config.withdrawals = "0"
    return config


def last_year_endings(config) -> list[float]:
    flows = prepare_flows(config)
    spec = _pack_spec(config, flows, None)
    flat = _call_engine(spec)
    years = int(config.max_year)
    paths = int(config.nb_projections)
    return [flat[path * years + (years - 1)] for path in range(paths)]


class PercentileAndConstraintTest(unittest.TestCase):
    def test_p10_and_deb_ranking(self) -> None:
        low = [float(index) for index in range(10)]
        self.assertEqual(percentile(low, 10), 0.9)
        self.assertGreater(p10_floor(50)(low), 0.0)
        self.assertEqual(p10_floor(-1)(low), 0.0)
        feasible = evaluate([10, 20, 30, 40], mean_over_std, [p10_floor(5)])
        infeasible = evaluate([10, 20, 30, 40], mean_over_std, [p10_floor(1000)])
        self.assertEqual(feasible[1], 0.0)
        self.assertGreater(infeasible[1], 0.0)

    def test_tenths_sum_to_one_hundred(self) -> None:
        mix = normalize_tenths({"bonds": 1, "stocks": 1, "crypto": 1})
        self.assertEqual(round(sum(mix.values()), 1), 100.0)
        fractions = softmax([0.0, 0.0, 1.0])
        self.assertAlmostEqual(sum(fractions), 1.0)
        self.assertGreater(fractions[2], fractions[0])


@unittest.skipUnless(rust_engine_available(), "libfinproj_engine is not available")
class SharedShockTest(unittest.TestCase):
    def test_base_mix_matches_run_packed_endings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = tiny_config(tmp)
            packed = last_year_endings(config)
            batch = score_candidates(config, [(None, None)])
            self.assertEqual(len(batch[0]), len(packed))
            for left, right in zip(batch[0], packed, strict=True):
                self.assertAlmostEqual(left, right, places=9)

    def test_two_mixes_match_separate_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = tiny_config(tmp)
            bonds = {"bonds": 100.0, "stocks": 0.0, "pmetal": 0.0, "crypto": 0.0, "real_estate": 0.0}
            stocks = {"bonds": 0.0, "stocks": 100.0, "pmetal": 0.0, "crypto": 0.0, "real_estate": 0.0}
            batch = score_candidates(config, [(bonds, None), (stocks, None)])
            config.risk_mix = dict(bonds)
            bond_endings = last_year_endings(config)
            config.risk_mix = dict(stocks)
            stock_endings = last_year_endings(config)
            for left, right in zip(batch[0], bond_endings, strict=True):
                self.assertAlmostEqual(left, right, places=9)
            for left, right in zip(batch[1], stock_endings, strict=True):
                self.assertAlmostEqual(left, right, places=9)

    def test_overlay_uses_the_same_returns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = tiny_config(tmp)
            years = int(config.max_year)
            none = [0.0] * years
            extra = [10_000.0] * years
            batch = score_candidates(config, [(None, none), (None, extra)])
            self.assertEqual(len(batch[0]), len(batch[1]))
            self.assertGreater(sum(batch[1]) / len(batch[1]), sum(batch[0]) / len(batch[0]))


class SeekLoopTest(unittest.TestCase):
    def test_elitism_keeps_the_best_on_a_fake_score(self) -> None:
        space = MixSpace(["bonds", "stocks"], {"bonds": 80.0, "stocks": 20.0})

        def score_fn(candidates):
            return [[(item.mix or {}).get("bonds", 0.0) + index for index in range(8)] for item in candidates]

        result = seek(
            space,
            default_config(),
            mean_over_std,
            [],
            population=8,
            generations=4,
            elite=2,
            rng=random.Random(3),
            score_fn=score_fn,
        )
        self.assertEqual(result.violation, 0.0)
        self.assertGreaterEqual((result.candidate.mix or {})["bonds"], 70.0)

    def test_two_valleys_are_both_kept(self) -> None:
        bonds = {"bonds": 90.0, "stocks": 10.0}
        stocks = {"bonds": 10.0, "stocks": 90.0}
        sample_a = [100.0 + index for index in range(8)]
        sample_b = [99.0 + index for index in range(8)]
        peaks = distinct_peaks(
            [
                (bonds, 10.0, 0.0, sample_a),
                (stocks, 9.7, 0.0, sample_b),
            ],
            relative=0.08,
            min_distance=25.0,
        )
        self.assertEqual(len(peaks), 2)
        self.assertEqual(peaks[0].mix["bonds"], 90.0)
        self.assertEqual(peaks[1].mix["stocks"], 90.0)

    def test_p5_constraint_can_replace_p10(self) -> None:
        def p5_floor(floor: float):
            def violation(endings):
                return max(0.0, floor - percentile(endings, 5))

            return violation

        low = evaluate([1, 2, 3, 4, 5, 6, 7, 8], mean_over_std, [p5_floor(100)])
        high = evaluate([1, 2, 3, 4, 5, 6, 7, 8], mean_over_std, [p5_floor(0)])
        self.assertGreater(low[1], 0.0)
        self.assertEqual(high[1], 0.0)


@unittest.skipUnless(rust_engine_available(), "libfinproj_engine is not available")
class SeekEngineTest(unittest.TestCase):
    def test_seek_returns_a_balanced_mix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = tiny_config(tmp)
            config.nb_projections = 24
            space = mix_space_for(config)
            result = seek(
                space,
                config,
                mean_over_std,
                [p10_floor(0.0)],
                population=8,
                generations=3,
                rng=random.Random(11),
            )
            mix = result.candidate.mix or {}
            self.assertEqual(round(sum(mix.values()), 1), 100.0)
            self.assertTrue(result.log)


if __name__ == "__main__":
    unittest.main()
