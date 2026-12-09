# finproj - optional inflation path for indexed cash flows
# Copyright (C) 2025-2026 Alex Scherer

"""Study-level inflation and the cash flows that follow it.

A missing inflation block draws nothing and leaves cash flows alone. Sigma of
zero is a constant rate and does not consume a random number. An uncorrelated
sigma draws on ``STREAM_INFLATION`` so the asset-return stream stays put.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from inv_proj import STREAM_INFLATION, STREAM_RETURNS, cholesky_decomposition, mix_seed


@dataclass(frozen=True)
class IndexedSeries:
    name: str
    start_index: int
    bases: tuple[float, ...]


@dataclass
class InflationParams:
    mu: float = 0.0
    sigma: float = 0.0
    phi: float = 0.0
    correlations: dict[str, float] = field(default_factory=dict)

    def correlated(self) -> bool:
        return self.sigma > 0 and any(value != 0 for value in self.correlations.values())


def validate_inflation(params: InflationParams) -> None:
    if params.sigma < 0:
        raise ValueError("inflation sigma must be zero or positive")
    if abs(params.phi) >= 1:
        raise ValueError("inflation memory must be between -1 and 1, not including the ends")
    for rho in params.correlations.values():
        if rho < -1 or rho > 1:
            raise ValueError("inflation correlation must be from -1 to 1")


def needs_inflation_block(params: InflationParams | None, indexed: list) -> bool:
    """True when the engine spec has to carry an inflation block."""
    if indexed:
        return True
    return params is not None and params.sigma > 0


def series_level(start_index: int, year: int, pi: list[float], mu: float) -> float:
    """1 in the series' first year, then compounded by each earlier year's rate."""
    if year <= start_index:
        return 1.0
    level = 1.0
    for step in range(start_index, year):
        rate = pi[step] if step >= 0 else mu
        level *= 1.0 + rate / 100.0
    return level


def apply_levels(
    settled: list[float],
    indexed: list[IndexedSeries],
    pi: list[float],
    mu: float,
) -> list[float]:
    out = list(settled)
    for series in indexed:
        for year, base in enumerate(series.bases):
            if base:
                out[year] += base * series_level(series.start_index, year, pi, mu)
    return out


def pi_path(mu: float, sigma: float, phi: float, innovations: list[float]) -> list[float]:
    """Inflation percent per year. Empty innovations, or sigma 0, stay on mu."""
    if sigma == 0 or not innovations:
        return [mu] * (len(innovations) or 0)
    scale = sigma * math.sqrt(1.0 - phi * phi)
    prev = mu
    path: list[float] = []
    for shock in innovations:
        current = mu + phi * (prev - mu) + scale * shock
        if current < -100.0:
            current = -100.0
        path.append(current)
        prev = current
    return path


def _joint_matrix(asset_ids: list[str], asset_corr: dict, inflation_corr: dict[str, float]) -> list[list[float]]:
    """Inflation is row 0 so its shock can move asset returns."""
    n = len(asset_ids)
    matrix = [[0.0] * (n + 1) for _ in range(n + 1)]
    index = {asset_id: i for i, asset_id in enumerate(asset_ids)}
    for i in range(n + 1):
        matrix[i][i] = 1.0
    for (left, right), rho in asset_corr.items():
        if left not in index or right not in index:
            continue
        i, j = index[left], index[right]
        matrix[i + 1][j + 1] = rho
        matrix[j + 1][i + 1] = rho
    for asset_id, rho in inflation_corr.items():
        if asset_id not in index:
            continue
        i = index[asset_id] + 1
        matrix[0][i] = rho
        matrix[i][0] = rho
    return matrix


def inflation_innovations(
    params: InflationParams,
    *,
    years: int,
    rng_seed: int,
    projection_id: int,
    asset_ids: list[str],
    asset_correlation: dict,
) -> list[float]:
    """Standard normals for the inflation shock. Asset draws are not consumed here when uncorrelated."""
    if params.sigma == 0 or years < 1:
        return [0.0] * years
    if not params.correlated():
        rng = random.Random(mix_seed(rng_seed, STREAM_INFLATION, projection_id))
        return [rng.gauss(0, 1) for _ in range(years)]
    asset_rng = random.Random(mix_seed(rng_seed, STREAM_RETURNS, projection_id))
    infl_rng = random.Random(mix_seed(rng_seed, STREAM_INFLATION, projection_id))
    joint = cholesky_decomposition(
        _joint_matrix(asset_ids, asset_correlation, params.correlations)
    )
    n = len(asset_ids)
    shocks: list[float] = []
    for _ in range(years):
        z = [asset_rng.gauss(0, 1) for _ in range(n)]
        z_inf = infl_rng.gauss(0, 1)
        extended = [z_inf, *z]
        shocks.append(sum(joint[0][col] * extended[col] for col in range(n + 1)))
    return shocks


def scaled_flows(
    settled: list[float],
    indexed: list[IndexedSeries],
    params: InflationParams | None,
    *,
    rng_seed: int,
    projection_id: int,
    asset_ids: list[str],
    asset_correlation: dict,
) -> list[float]:
    """Settled cash plus indexed bases grown by this projection's inflation path."""
    if not indexed and (params is None or params.sigma == 0):
        return list(settled)
    mu = 0.0 if params is None else params.mu
    sigma = 0.0 if params is None else params.sigma
    phi = 0.0 if params is None else params.phi
    if params is None:
        innovations = [0.0] * len(settled)
    else:
        innovations = inflation_innovations(
            params,
            years=len(settled),
            rng_seed=rng_seed,
            projection_id=projection_id,
            asset_ids=asset_ids,
            asset_correlation=asset_correlation,
        )
    path = pi_path(mu, sigma, phi, innovations)
    return apply_levels(settled, indexed, path, mu)


def joint_cholesky(asset_ids: list[str], asset_correlation: dict, params: InflationParams):
    return cholesky_decomposition(_joint_matrix(asset_ids, asset_correlation, params.correlations))
