# finproj - Rust Monte Carlo engine called from Python
# Copyright (C) 2025-2026 Alex Scherer
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Run the finproj projection engine in Rust.

Build once from the repository root:

    cargo build --release --manifest-path rust/Cargo.toml -p finproj_engine

Then:

    from rust_engine import run_simulation_rust
    result = run_simulation_rust(config)

``result`` has the same ``nav_observers`` and ``nav_fan`` objects as
``inv_proj_runner.run_simulation``. Draws use CPython's random generator, so
the same seed produces the same net-asset-value paths. Plain contribution and
withdrawal schedules are passed in as one vector. A custom Viva program is
still drawn in Python, once per projection, and the portfolio math runs in Rust.

Pass ``write_outputs=True`` to also write ``output/output.csv`` and
``output/audit.txt``.
"""

from __future__ import annotations

import ctypes
import struct
from collections.abc import Callable
from pathlib import Path

from inv_proj import (
    STREAM_VIVA,
    NavFanObserver,
    StatisticalObserver,
    cv,
    mix_seed,
)
from flow_parts import FlowPartsWriter, flat_audit
from inv_proj_runner import (
    RunResult,
    SimulationConfig,
    _build_flow_engine,
    _clamp_period_range,
    _positive_amount,
    nav_observer_years,
    sync_config_with_catalog,
    validate_allocation,
    validate_correlation,
)

_LIB: ctypes.CDLL | None = None
_ProgressCB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)


def _library_path() -> Path:
    root = Path(__file__).resolve().parent.parent / "rust" / "target"
    names = (
        "libfinproj_engine.dylib",
        "libfinproj_engine.so",
        "finproj_engine.dll",
    )
    for build in ("release", "debug"):
        for name in names:
            candidate = root / build / name
            if candidate.is_file():
                return candidate
    raise FileNotFoundError(
        "Rust engine is not built. From the finproj folder run: "
        "cargo build --release --manifest-path rust/Cargo.toml -p finproj_engine"
    )


def rust_engine_available() -> bool:
    """True when the compiled Rust library loads on this machine."""
    try:
        _library()
    except (OSError, AttributeError):
        return False
    return True


def _library() -> ctypes.CDLL:
    global _LIB
    if _LIB is None:
        lib = ctypes.CDLL(str(_library_path()))
        lib.finproj_run.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_double)),
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.finproj_run.restype = ctypes.c_int
        lib.finproj_free.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_size_t]
        lib.finproj_free.restype = None
        if hasattr(lib, "finproj_run_with_progress"):
            lib.finproj_run_with_progress.argtypes = [
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.POINTER(ctypes.c_double)),
                ctypes.POINTER(ctypes.c_size_t),
                ctypes.c_char_p,
                ctypes.c_size_t,
                _ProgressCB,
                ctypes.c_void_p,
            ]
            lib.finproj_run_with_progress.restype = ctypes.c_int
        if hasattr(lib, "finproj_run_candidates"):
            lib.finproj_run_candidates.argtypes = [
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.POINTER(ctypes.POINTER(ctypes.c_double)),
                ctypes.POINTER(ctypes.c_size_t),
                ctypes.c_char_p,
                ctypes.c_size_t,
            ]
            lib.finproj_run_candidates.restype = ctypes.c_int
        _LIB = lib
    return _LIB


class _Packer:
    def __init__(self) -> None:
        self._buf = bytearray()

    def bytes(self, data: bytes) -> None:
        self._buf.extend(data)

    def u8(self, value: int) -> None:
        self._buf.extend(struct.pack("<B", int(value) & 0xFF))

    def u32(self, value: int) -> None:
        self._buf.extend(struct.pack("<I", int(value)))

    def u64(self, value: int) -> None:
        self._buf.extend(struct.pack("<Q", int(value) & 0xFFFFFFFFFFFFFFFF))

    def i32(self, value: int) -> None:
        self._buf.extend(struct.pack("<i", int(value)))

    def f64(self, value: float) -> None:
        self._buf.extend(struct.pack("<d", float(value)))

    def text(self, value: str) -> None:
        raw = value.encode("utf-8")
        self.u32(len(raw))
        self.bytes(raw)

    def finish(self) -> bytes:
        return bytes(self._buf)


def _flat_audit(config: SimulationConfig) -> dict[str, list[float]]:
    years = int(config.max_year)
    contribution = 0.0
    contribution_from = 1
    contribution_to = years
    if _positive_amount(config.contributions) > 0:
        contribution = cv(config.contributions.strip())
        contribution_from, contribution_to = _clamp_period_range(
            config.contributions_from_period,
            config.contributions_to_period,
            years,
        )
    withdrawal = 0.0
    withdrawal_from = 1
    withdrawal_to = years
    if _positive_amount(config.withdrawals) > 0:
        withdrawal = cv(config.withdrawals.strip().lstrip("-"))
        withdrawal_from, withdrawal_to = _clamp_period_range(
            config.withdrawals_from_period,
            config.withdrawals_to_period,
            years,
        )
    return flat_audit(
        years,
        contribution,
        contribution_from,
        contribution_to,
        withdrawal,
        withdrawal_from,
        withdrawal_to,
    )


def _flat_flows(config: SimulationConfig) -> list[float]:
    audit = _flat_audit(config)
    return [audit["contributions"][index] + audit["withdrawals"][index] for index in range(int(config.max_year))]


def _write_flat_parts(config: SimulationConfig) -> None:
    audit = _flat_audit(config)
    with FlowPartsWriter(config.output_dir / "flows.csv") as parts:
        for simulation in range(1, int(config.nb_projections) + 1):
            parts.add(simulation, audit)


def _align_indexed(per_projection: list[list]) -> list[list]:
    """Give every projection the same series slots.

    A path that never draws a flow, or draws it from another year, keeps a
    zero series in that slot. The inflation level is then applied uniformly.
    """
    from viva_adapter import IndexedFlow

    keys: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    width = 0
    for row in per_projection:
        for series in row:
            width = len(series.bases)
            key = (series.name, int(series.start_index))
            if key not in seen:
                seen.add(key)
                keys.append(key)
    if not keys:
        return per_projection
    aligned: list[list] = []
    for row in per_projection:
        by_key = {(series.name, int(series.start_index)): series for series in row}
        aligned.append(
            [
                by_key[key]
                if key in by_key
                else IndexedFlow(key[0], key[1], tuple(0.0 for _ in range(width)))
                for key in keys
            ]
        )
    return aligned


def _share_indexed(per_projection: list[list]) -> list:
    if not per_projection or all(not row for row in per_projection):
        return []
    per_projection = _align_indexed(per_projection)

    def signature(row: list) -> list[tuple]:
        return [(series.start_index, series.bases) for series in row]

    first = signature(per_projection[0])
    if all(signature(row) == first for row in per_projection):
        return list(per_projection[0])
    return per_projection


def _share_rates(per_projection: list[list[float]]) -> list:
    """One shared schedule when every draw agrees, otherwise one row per draw."""
    if not per_projection:
        return []
    if all(all(value == 0.0 for value in row) for row in per_projection):
        return []
    first = per_projection[0]
    if all(row == first for row in per_projection):
        return list(first)
    return per_projection


def _flow_matrix(config: SimulationConfig) -> list[list[float]] | None:
    """Per-projection flows when a custom Viva program is present.

    Each draw already carries an audit of named amounts. Those rows are written
    to ``flows.csv`` and then dropped, so the names are not held for the whole run.
    """
    from viva_adapter import summed_wealth_rates

    if not (config.viva_source or "").strip():
        return None
    engine = _build_flow_engine(config)
    matrix: list[list[float]] = []
    indexed_rows: list[list] = []
    wealth_rows: list[list[float]] = []
    with FlowPartsWriter(config.output_dir / "flows.csv") as parts:
        for projection in range(int(config.nb_projections)):
            seed = mix_seed(config.rng_seed, STREAM_VIVA, projection + 1)
            drawn = engine.draw_flows(seed=seed)
            matrix.append(list(drawn.flows))
            indexed_rows.append(list(drawn.indexed))
            wealth_rows.append(summed_wealth_rates(drawn.wealth, drawn.horizon_years))
            parts.add(
                projection + 1,
                drawn.audit,
                {series.name: list(series.rates) for series in drawn.wealth},
            )
    config.indexed_series = _share_indexed(indexed_rows)
    config.wealth_rates = _share_rates(wealth_rows)
    return matrix


def prepare_flows(config: SimulationConfig) -> list[float] | list[list[float]]:
    """Cash-flow schedule for every projection. Viva draws use the global projection id."""
    matrix = _flow_matrix(config)
    if matrix is not None:
        return matrix
    config.indexed_series = []
    config.wealth_rates = []
    _write_flat_parts(config)
    return _flat_flows(config)


def _pack_spec(
    config: SimulationConfig,
    flows,
    outputs: tuple[Path, Path] | None = None,
    *,
    projection_count: int | None = None,
    start_projection: int = 0,
    append_outputs: bool = False,
) -> bytes:
    """Pack the simulation configuration into a binary specification. Used by Rust."""
    asset_ids = list(config.risk_param.keys())
    index = {asset_id: i for i, asset_id in enumerate(asset_ids)}

    def require(asset_id: str, label: str) -> int:
        if asset_id not in index:
            raise ValueError(f"{label} asset {asset_id} has no return distribution")
        return index[asset_id]

    pack = _Packer()
    count = int(config.nb_projections if projection_count is None else projection_count)
    indexed = _indexed_for_slice(config, start_projection, count)
    wealth = _wealth_for_slice(config, start_projection, count)
    from inflation import needs_inflation_block, validate_inflation

    params = config.inflation
    if params is not None:
        validate_inflation(params)
    needs_inflation = needs_inflation_block(params, indexed)
    needs_wealth = _wealth_present(wealth)
    needs_tax = _tax_active(config)
    if needs_tax:
        pack.bytes(b"FPR4")
    elif needs_wealth:
        pack.bytes(b"FPR3")
    elif needs_inflation:
        pack.bytes(b"FPR2")
    else:
        pack.bytes(b"FPR1")
    pack.u32(len(asset_ids))
    pack.u32(config.max_year)
    pack.u32(count)
    pack.u32(start_projection)
    pack.u64(config.rng_seed)
    pack.f64(cv(config.initial_capital))
    pack.f64(cv(config.cash_buffer))
    pack.u32(require(config.asset_catalog.liquidity_id(), "liquidity"))
    pack.u32(require(config.asset_catalog.shortfall_id(), "shortfall"))
    pack.u32(require(config.asset_catalog.replenishment_id(), "replenishment"))

    mix_items = [(asset_id, weight) for asset_id, weight in config.risk_mix.items()]
    if not mix_items:
        raise ValueError("risk mix is empty")
    pack.u32(len(mix_items))
    for asset_id, weight in mix_items:
        if asset_id not in index:
            raise ValueError(f"mix asset {asset_id} has no return distribution")
        pack.u32(index[asset_id])
        pack.f64(weight)
        pack.u8(1 if config.asset_catalog.get(asset_id).rebalance else 0)

    for asset_id in asset_ids:
        segments = config.risk_param[asset_id]
        pack.u32(len(segments))
        for segment in segments:
            kind = segment.get("rv", "norm")
            if kind != "norm":
                raise ValueError(f"Unknown random variable class '{kind}'")
            pack.u32(int(segment["from_year"]))
            pack.f64(segment["mu"])
            pack.f64(segment["sigma"])

    correlations = []
    for (left, right), rho in config.risk_correlation.items():
        if left not in index or right not in index:
            raise ValueError(f"Unknown risk class in correlation: {left}, {right}")
        correlations.append((index[left], index[right], rho))
    pack.u32(len(correlations))
    for left, right, rho in correlations:
        pack.u32(left)
        pack.u32(right)
        pack.f64(rho)

    if flows and isinstance(flows[0], list):
        matrix = flows
        if len(matrix) != count:
            raise ValueError("flow matrix does not match the number of projections")
        pack.u32(1)
        for row in matrix:
            if len(row) != int(config.max_year):
                raise ValueError("a flow row does not match the horizon")
            for value in row:
                pack.f64(value)
    else:
        shared = flows
        if len(shared) != int(config.max_year):
            raise ValueError("flow schedule does not match the horizon")
        pack.u32(0)
        for value in shared:
            pack.f64(value)

    if needs_tax:
        if needs_inflation:
            pack.u32(1)
            _pack_inflation(pack, config, index, indexed, params)
        else:
            pack.u32(0)
        if needs_wealth:
            _pack_wealth(pack, wealth, int(config.max_year))
        else:
            pack.u32(0)
            for _ in range(int(config.max_year)):
                pack.f64(0.0)
        _pack_tax(pack, config, asset_ids)
    elif needs_wealth:
        if needs_inflation:
            pack.u32(1)
            _pack_inflation(pack, config, index, indexed, params)
        else:
            pack.u32(0)
        _pack_wealth(pack, wealth, int(config.max_year))
    elif needs_inflation:
        _pack_inflation(pack, config, index, indexed, params)

    if outputs is not None:
        name_map = config.asset_catalog.name_map()
        asset_ids = list(config.risk_param.keys())
        pack.u32(len(asset_ids))
        for asset_id in asset_ids:
            pack.text(str(name_map.get(asset_id, asset_id)))
        csv_path, audit_path = outputs
        pack.u32(1 if append_outputs else 0)
        pack.text(str(csv_path))
        pack.text(str(audit_path))
    return pack.finish()


def _tax_active(config: SimulationConfig) -> bool:
    tax = getattr(config, "tax", None)
    return tax is not None and bool(tax.active())


def _pack_tax(pack: _Packer, config: SimulationConfig, asset_ids: list[str]) -> None:
    tax = config.tax
    pack.f64(float(tax.ordinary))
    pack.f64(float(tax.gains))
    for asset_id in asset_ids:
        pack.f64(float(tax.yields.get(asset_id, 0.0)))
        taxable, deferred, free = tax.shares.get(asset_id, (1.0, 0.0, 0.0))
        pack.f64(float(taxable))
        pack.f64(float(deferred))
        pack.f64(float(free))
        pack.f64(float(tax.basis_ratio.get(asset_id, 1.0)))


def _wealth_for_slice(config: SimulationConfig, start: int, count: int) -> list:
    rates = getattr(config, "wealth_rates", None) or []
    if not rates:
        return []
    if isinstance(rates[0], list):
        return rates[start : start + count]
    return rates


def _wealth_present(wealth: list) -> bool:
    if not wealth:
        return False
    rows = wealth if isinstance(wealth[0], list) else [wealth]
    return any(value != 0.0 for row in rows for value in row)


def _pack_wealth(pack: _Packer, wealth: list, years: int) -> None:
    per_projection = bool(wealth) and isinstance(wealth[0], list)
    pack.u32(1 if per_projection else 0)
    rows = wealth if per_projection else [wealth]
    for row in rows:
        if len(row) != years:
            raise ValueError("a wealth-rate row does not match the horizon")
        for value in row:
            pack.f64(value)


def _indexed_for_slice(config: SimulationConfig, start: int, count: int) -> list:
    series = config.indexed_series or []
    if not series:
        return []
    if isinstance(series[0], list):
        return series[start : start + count]
    return series


def _pack_inflation(pack: _Packer, config: SimulationConfig, index: dict[str, int], indexed: list, params) -> None:
    mu = 0.0 if params is None else float(params.mu)
    sigma = 0.0 if params is None else float(params.sigma)
    phi = 0.0 if params is None else float(params.phi)
    pack.f64(mu)
    pack.f64(sigma)
    pack.f64(phi)
    pairs = []
    if params is not None:
        for asset_id, rho in params.correlations.items():
            if asset_id not in index or float(rho) == 0.0:
                continue
            pairs.append((index[asset_id], float(rho)))
    pack.u32(len(pairs))
    for asset_index, rho in pairs:
        pack.u32(asset_index)
        pack.f64(rho)
    per_projection = bool(indexed) and isinstance(indexed[0], list)
    pack.u32(1 if per_projection else 0)
    rows = indexed if per_projection else [indexed]
    n_series = len(rows[0]) if rows and rows[0] else 0
    if per_projection and any(len(row) != n_series for row in rows):
        raise ValueError("inflation series differ in count across projections")
    pack.u32(n_series)
    years = int(config.max_year)
    for row in rows:
        for series in row:
            if len(series.bases) != years:
                raise ValueError("an inflation series does not match the horizon")
            pack.i32(int(series.start_index))
            for value in series.bases:
                pack.f64(value)


def _call_engine(
    spec: bytes,
    progress_callback: Callable[[int, int], None] | None = None,
) -> list[float]:
    lib = _library()
    buffer = (ctypes.c_uint8 * len(spec)).from_buffer_copy(spec)
    out_ptr = ctypes.POINTER(ctypes.c_double)()
    out_count = ctypes.c_size_t()
    err = ctypes.create_string_buffer(1024)
    callback = None
    if progress_callback is not None and hasattr(lib, "finproj_run_with_progress"):

        def _on_progress(current: int, total: int, _user: object) -> None:
            try:
                progress_callback(int(current), int(total))
            except Exception:
                return

        callback = _ProgressCB(_on_progress)
        code = lib.finproj_run_with_progress(
            ctypes.cast(buffer, ctypes.c_void_p),
            len(spec),
            ctypes.byref(out_ptr),
            ctypes.byref(out_count),
            err,
            len(err),
            callback,
            None,
        )
    else:
        code = lib.finproj_run(
            ctypes.cast(buffer, ctypes.c_void_p),
            len(spec),
            ctypes.byref(out_ptr),
            ctypes.byref(out_count),
            err,
            len(err),
        )
    if code != 0:
        message = err.value.decode("utf-8", errors="replace") or "rust engine failed"
        raise ValueError(message)
    count = int(out_count.value)
    values = [out_ptr[i] for i in range(count)]
    lib.finproj_free(out_ptr, count)
    return values


def _pack_candidates(
    config: SimulationConfig,
    candidates: list[tuple[dict[str, float] | None, list[float] | None]],
) -> bytes:
    asset_ids = list(config.risk_param.keys())
    index = {asset_id: i for i, asset_id in enumerate(asset_ids)}
    years = int(config.max_year)
    pack = _Packer()
    pack.u32(len(candidates))
    for mix, overlay in candidates:
        if mix is None:
            pack.u32(0)
        else:
            items = list(mix.items())
            pack.u32(len(items))
            for asset_id, weight in items:
                if asset_id not in index:
                    raise ValueError(f"mix asset {asset_id} has no return distribution")
                pack.u32(index[asset_id])
                pack.f64(weight)
        values = list(overlay) if overlay is not None else [0.0] * years
        if len(values) != years:
            raise ValueError("overlay does not match the horizon")
        for value in values:
            pack.f64(value)
    return pack.finish()


def score_candidates(
    config: SimulationConfig,
    candidates: list[tuple[dict[str, float] | None, list[float] | None]],
    *,
    flows: list[float] | list[list[float]] | None = None,
) -> list[list[float]]:
    """Ending NAV for each candidate on one shared return draw.

    Each candidate is ``(mix, overlay)``. ``mix`` is investable weights in
    percent, or ``None`` to keep the spec mix. ``overlay`` is a yearly cash
    add-on (positive contribution, negative withdrawal), or ``None`` for zeros.
    Returns ``endings[candidate][path]``.
    """
    if not candidates:
        raise ValueError("at least one candidate is required")
    if int(config.nb_projections) < 1:
        raise ValueError("nb_projections must be at least 1")
    if int(config.max_year) < 1:
        raise ValueError("max_year must be at least 1")
    sync_config_with_catalog(config)
    config.asset_catalog.validate()
    validate_allocation(config.risk_mix, config.asset_catalog)
    validate_correlation(config.risk_param, config.risk_correlation)
    for mix, _overlay in candidates:
        if mix is not None:
            validate_allocation(mix, config.asset_catalog)
    if flows is None:
        flows = prepare_flows(config)
    spec = _pack_spec(config, flows, None)
    packed = _pack_candidates(config, candidates)
    lib = _library()
    if not hasattr(lib, "finproj_run_candidates"):
        raise AttributeError(
            "This libfinproj_engine has no finproj_run_candidates. "
            "Rebuild with cargo build --release --manifest-path rust/Cargo.toml -p finproj_engine"
        )
    spec_buf = (ctypes.c_uint8 * len(spec)).from_buffer_copy(spec)
    cand_buf = (ctypes.c_uint8 * len(packed)).from_buffer_copy(packed)
    out_ptr = ctypes.POINTER(ctypes.c_double)()
    out_count = ctypes.c_size_t()
    err = ctypes.create_string_buffer(1024)
    code = lib.finproj_run_candidates(
        ctypes.cast(spec_buf, ctypes.c_void_p),
        len(spec),
        ctypes.cast(cand_buf, ctypes.c_void_p),
        len(packed),
        ctypes.byref(out_ptr),
        ctypes.byref(out_count),
        err,
        len(err),
    )
    if code != 0:
        message = err.value.decode("utf-8", errors="replace") or "rust engine failed"
        raise ValueError(message)
    count = int(out_count.value)
    values = [out_ptr[i] for i in range(count)]
    lib.finproj_free(out_ptr, count)
    n_proj = int(config.nb_projections)
    n_cand = len(candidates)
    if count != n_cand * n_proj:
        raise ValueError(f"expected {n_cand * n_proj} endings, got {count}")
    return [values[i * n_proj : (i + 1) * n_proj] for i in range(n_cand)]


def run_simulation_rust(
    config: SimulationConfig,
    write_outputs: bool = False,
    *,
    start_projection: int = 0,
    projection_count: int | None = None,
    append_outputs: bool = False,
    flows: list[float] | list[list[float]] | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> RunResult:
    """Project ``config`` in the Rust engine and return Python observer objects.

    ``start_projection`` is the 0-based index of the first path in this call.
    ``projection_count`` limits how many paths this call runs. Seeds stay the
    same as a full run, so the GUI can redraw every few hundred paths.
    ``progress_callback(done, total)`` is called from Rust after each path in
    this slice when the compiled library exposes ``finproj_run_with_progress``.
    """
    if int(config.nb_projections) < 1:
        raise ValueError("nb_projections must be at least 1")
    if int(config.max_year) < 1:
        raise ValueError("max_year must be at least 1")
    count = int(config.nb_projections if projection_count is None else projection_count)
    start = int(start_projection)
    if count < 1 or start < 0 or start + count > int(config.nb_projections):
        raise ValueError("projection slice is outside the run")

    sync_config_with_catalog(config)
    config.asset_catalog.validate()
    validate_allocation(config.risk_mix, config.asset_catalog)
    validate_correlation(config.risk_param, config.risk_correlation)

    if flows is None:
        full = prepare_flows(config)
        if full and isinstance(full[0], list):
            flows = full[start : start + count]
        else:
            flows = full
    outputs = None
    if write_outputs:
        config.output_dir.mkdir(parents=True, exist_ok=True)
        outputs = (
            config.output_dir / "output.csv",
            config.output_dir / "audit.txt",
        )
    spec = _pack_spec(
        config,
        flows,
        outputs,
        projection_count=count,
        start_projection=start,
        append_outputs=append_outputs,
    )
    flat = _call_engine(spec, progress_callback)

    n_proj = count
    n_years = int(config.max_year)
    expected = n_proj * n_years
    if len(flat) != expected:
        raise RuntimeError(f"rust engine returned {len(flat)} values, expected {expected}")

    fan = NavFanObserver(n_years)
    for year in range(1, n_years + 1):
        fan.values_by_year[year] = [flat[p * n_years + (year - 1)] for p in range(n_proj)]

    observers: dict[str, StatisticalObserver] = {}
    for year in nav_observer_years(n_years):
        observer = StatisticalObserver()
        observer.values = list(fan.values_by_year[year])
        observers[f"Net Asset Value @ year {year:>2}"] = observer

    return RunResult(
        nav_observers=observers,
        nav_fan=fan,
        output_csv=config.output_dir / "output.csv",
        audit_path=config.output_dir / "audit.txt",
    )
