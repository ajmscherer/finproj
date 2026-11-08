# finproj - genetic search over mixes (and later flows) on shared shocks
# Copyright (C) 2026 Alex Scherer
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Goal seek: a genetic algorithm that does not know what a mix is.

The engine scores candidates on one shared return draw and returns ending
NAV samples. Python utilities and constraints read those samples. MixSpace
is the first decision space. A later FlowSpace can decode genes into a
yearly cash overlay with the mix frozen.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from inv_proj_runner import (
    DEFAULT_RISK_MIX_PRESETS,
    SimulationConfig,
    investable_asset_ids,
)
from rust_engine import score_candidates

Utility = Callable[[Sequence[float]], float]
Constraint = Callable[[Sequence[float]], float]


@dataclass(frozen=True)
class Candidate:
    mix: dict[str, float] | None = None
    overlay: list[float] | None = None


def percentile(values: Sequence[float], q: float) -> float:
    if not values:
        raise ValueError("no samples")
    ordered = sorted(values)
    if q <= 0:
        return ordered[0]
    if q >= 100:
        return ordered[-1]
    pos = (q / 100.0) * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def mean_over_std(endings: Sequence[float]) -> float:
    if len(endings) < 2:
        raise ValueError("need at least two paths")
    mean = sum(endings) / len(endings)
    var = sum((value - mean) ** 2 for value in endings) / (len(endings) - 1)
    if var <= 0.0:
        raise ValueError("zero std")
    return mean / math.sqrt(var)


def median_over_std(endings: Sequence[float]) -> float:
    if len(endings) < 2:
        raise ValueError("need at least two paths")
    ordered = sorted(endings)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        median = ordered[mid]
    else:
        median = 0.5 * (ordered[mid - 1] + ordered[mid])
    mean = sum(endings) / len(endings)
    var = sum((value - mean) ** 2 for value in endings) / (len(endings) - 1)
    if var <= 0.0:
        raise ValueError("zero std")
    return median / math.sqrt(var)


def p10_floor(floor: float) -> Constraint:
    def violation(endings: Sequence[float]) -> float:
        return max(0.0, floor - percentile(endings, 10))

    return violation


def normalize_tenths(mix: dict[str, float]) -> dict[str, float]:
    """Scale to 100% in tenths. The largest weight takes the rounding remainder."""
    keys = list(mix.keys())
    total = sum(mix[key] for key in keys)
    if total <= 0:
        raise ValueError("mix sums to 0")
    tenths = [(mix[key] / total) * 1000.0 for key in keys]
    rounded = [int(round(value)) for value in tenths]
    drift = 1000 - sum(rounded)
    largest = 0
    for index in range(1, len(tenths)):
        if tenths[index] > tenths[largest]:
            largest = index
    rounded[largest] += drift
    return {key: rounded[index] / 10.0 for index, key in enumerate(keys)}


def softmax(logits: Sequence[float]) -> list[float]:
    peak = max(logits)
    exps = [math.exp(value - peak) for value in logits]
    total = sum(exps)
    return [value / total for value in exps]


def _logits_from_mix(mix: dict[str, float], keys: Sequence[str]) -> list[float]:
    weights = [max(mix.get(key, 0.0), 1e-9) for key in keys]
    total = sum(weights)
    return [math.log(weight / total) for weight in weights]


class MixSpace:
    """Logits → investable weights that sum to 100%."""

    def __init__(self, asset_ids: Sequence[str], current: dict[str, float]):
        if not asset_ids:
            raise ValueError("MixSpace needs investable assets")
        self.asset_ids = list(asset_ids)
        self.current = normalize_tenths({key: current.get(key, 0.0) for key in self.asset_ids})

    @property
    def n_genes(self) -> int:
        return len(self.asset_ids)

    def decode(self, genes: Sequence[float]) -> Candidate:
        fractions = softmax(genes)
        raw = {key: fractions[index] * 100.0 for index, key in enumerate(self.asset_ids)}
        return Candidate(mix=normalize_tenths(raw), overlay=None)

    def seed_population(self, size: int, rng: random.Random) -> list[list[float]]:
        seeds = [_logits_from_mix(self.current, self.asset_ids)]
        for preset in DEFAULT_RISK_MIX_PRESETS.values():
            clipped = {key: preset.get(key, 0.0) for key in self.asset_ids}
            if sum(clipped.values()) <= 0:
                continue
            seeds.append(_logits_from_mix(normalize_tenths(clipped), self.asset_ids))
        while len(seeds) < size:
            draws = [rng.gammavariate(1.0, 1.0) for _ in self.asset_ids]
            total = sum(draws)
            mix = {key: draws[index] / total * 100.0 for index, key in enumerate(self.asset_ids)}
            seeds.append(_logits_from_mix(mix, self.asset_ids))
        return seeds[:size]

    def format(self, candidate: Candidate) -> dict[str, float]:
        return dict(candidate.mix or {})


def mix_space_for(config: SimulationConfig) -> MixSpace:
    ids = [
        asset_id
        for asset_id in investable_asset_ids(config.asset_catalog)
        if asset_id in config.risk_param
    ]
    return MixSpace(ids, config.risk_mix)


def evaluate(
    endings: Sequence[float],
    utility: Utility,
    constraints: Sequence[Constraint],
) -> tuple[float, float]:
    """Return (score, violation). Infeasible rows use score 0 and violation > 0."""
    violation = 0.0
    for constraint in constraints:
        violation += constraint(endings)
    if violation > 0.0:
        return 0.0, violation
    try:
        return utility(endings), 0.0
    except ValueError:
        return 0.0, 1.0


def _better(left: tuple[float, float], right: tuple[float, float]) -> bool:
    """Deb 2000: feasible beats infeasible; then lower violation; then higher score."""
    left_score, left_fail = left
    right_score, right_fail = right
    left_ok = left_fail <= 0.0
    right_ok = right_fail <= 0.0
    if left_ok != right_ok:
        return left_ok
    if not left_ok:
        return left_fail < right_fail
    return left_score > right_score


def _tournament(
    population: list[list[float]],
    fitness: list[tuple[float, float]],
    rng: random.Random,
    k: int = 3,
) -> list[float]:
    pick = rng.randrange(len(population))
    for _ in range(k - 1):
        other = rng.randrange(len(population))
        if _better(fitness[other], fitness[pick]):
            pick = other
    return list(population[pick])


def _blend(a: Sequence[float], b: Sequence[float], rng: random.Random) -> list[float]:
    mix = rng.random()
    return [mix * a[i] + (1.0 - mix) * b[i] for i in range(len(a))]


def _mutate(genes: list[float], rng: random.Random, sigma: float, drop_p: float) -> list[float]:
    next_genes = [value + rng.gauss(0.0, sigma) for value in genes]
    if rng.random() < drop_p and next_genes:
        next_genes[rng.randrange(len(next_genes))] = -20.0
    return next_genes


@dataclass
class Peak:
    mix: dict[str, float]
    score: float
    violation: float
    p10: float
    mean: float
    std: float
    median: float


@dataclass
class SeekResult:
    candidate: Candidate
    score: float
    violation: float
    endings: list[float]
    log: list[str]
    peaks: list[Peak]


def _sample_stats(endings: Sequence[float]) -> tuple[float, float, float, float]:
    n = len(endings)
    mean = sum(endings) / n
    var = sum((value - mean) ** 2 for value in endings) / (n - 1) if n > 1 else 0.0
    std = math.sqrt(var)
    ordered = sorted(endings)
    mid = n // 2
    median = ordered[mid] if n % 2 else 0.5 * (ordered[mid - 1] + ordered[mid])
    return mean, std, median, percentile(endings, 10)


def mix_distance(left: dict[str, float], right: dict[str, float]) -> float:
    keys = set(left) | set(right)
    return 0.5 * sum(abs(left.get(key, 0.0) - right.get(key, 0.0)) for key in keys)


def distinct_peaks(
    rows: Sequence[tuple[dict[str, float], float, float, Sequence[float]]],
    *,
    relative: float = 0.08,
    min_distance: float = 25.0,
    limit: int = 3,
) -> list[Peak]:
    """Keep the best mix, plus others nearly as good that sit far away in weight space."""
    feasible = [(mix, score, sample) for mix, score, violation, sample in rows if violation <= 0.0]
    if not feasible:
        weakest = min(rows, key=lambda row: row[2])
        mix, score, violation, sample = weakest
        mean, std, median, p10 = _sample_stats(sample)
        return [Peak(mix=mix, score=score, violation=violation, p10=p10, mean=mean, std=std, median=median)]
    feasible = sorted(feasible, key=lambda row: row[1], reverse=True)
    best = feasible[0][1]
    if best > 0:
        close = [row for row in feasible if row[1] >= best * (1.0 - relative)]
    else:
        slack = relative * max(abs(best), 1e-9)
        close = [row for row in feasible if abs(row[1] - best) <= slack]
    peaks: list[Peak] = []
    for mix, score, sample in close:
        if any(mix_distance(mix, peak.mix) < min_distance for peak in peaks):
            continue
        mean, std, median, p10 = _sample_stats(sample)
        peaks.append(
            Peak(mix=mix, score=score, violation=0.0, p10=p10, mean=mean, std=std, median=median)
        )
        if len(peaks) >= limit:
            break
    return peaks


def seek(
    space: MixSpace,
    config: SimulationConfig,
    utility: Utility,
    constraints: Sequence[Constraint],
    *,
    population: int = 16,
    generations: int = 8,
    elite: int = 2,
    mutation_sigma: float = 0.35,
    drop_p: float = 0.08,
    rng: random.Random | None = None,
    score_fn: Callable[[list[Candidate]], list[list[float]]] | None = None,
) -> SeekResult:
    rng = rng or random.Random(config.rng_seed)
    genes = space.seed_population(population, rng)
    history: list[str] = []

    def score_all(batch: list[list[float]]) -> tuple[list[Candidate], list[list[float]], list[tuple[float, float]]]:
        decoded = [space.decode(row) for row in batch]
        if score_fn is not None:
            samples = score_fn(decoded)
        else:
            packed = [(item.mix, item.overlay) for item in decoded]
            samples = score_candidates(config, packed)
        fits = [evaluate(sample, utility, constraints) for sample in samples]
        return decoded, samples, fits

    hall: list[tuple[dict[str, float], float, float, list[float]]] = []

    def remember(decoded_rows: list[Candidate], samples_rows: list[list[float]], fits: list[tuple[float, float]]) -> None:
        for item, sample, fit in zip(decoded_rows, samples_rows, fits, strict=True):
            if item.mix is None:
                continue
            hall.append((dict(item.mix), fit[0], fit[1], list(sample)))

    decoded, samples, fitness = score_all(genes)
    remember(decoded, samples, fitness)
    best = 0
    for index in range(1, len(fitness)):
        if _better(fitness[index], fitness[best]):
            best = index
    history.append(
        f"gen 0 score={fitness[best][0]:.6g} violation={fitness[best][1]:.6g} mix={space.format(decoded[best])}"
    )

    for generation in range(1, generations + 1):
        order = list(range(len(genes)))
        order.sort(key=lambda index: (fitness[index][1] > 0.0, fitness[index][1], -fitness[index][0]))
        next_genes = [list(genes[index]) for index in order[:elite]]
        while len(next_genes) < population:
            a = _tournament(genes, fitness, rng)
            b = _tournament(genes, fitness, rng)
            child = _mutate(_blend(a, b, rng), rng, mutation_sigma, drop_p)
            next_genes.append(child)
        genes = next_genes
        decoded, samples, fitness = score_all(genes)
        remember(decoded, samples, fitness)
        best = 0
        for index in range(1, len(fitness)):
            if _better(fitness[index], fitness[best]):
                best = index
        history.append(
            f"gen {generation} score={fitness[best][0]:.6g} violation={fitness[best][1]:.6g} mix={space.format(decoded[best])}"
        )

    peaks = distinct_peaks(hall)
    winner = peaks[0]
    return SeekResult(
        candidate=Candidate(mix=winner.mix, overlay=None),
        score=winner.score,
        violation=winner.violation,
        endings=list(samples[best]),
        log=history,
        peaks=peaks,
    )
