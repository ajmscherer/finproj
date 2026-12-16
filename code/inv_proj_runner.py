# finproj - Stochastic Financial Projections to optimize asset management
# Copyright (C) 2025-2026 Alex Scherer
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Alternative licensing under a commercial license is available; see LICENSE
# and COMMERCIAL-LICENSE.md in the project root.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import copy
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asset_classes import AssetCatalog, default_asset_catalog
from inv_proj import (
    STREAM_INFLATION,
    STREAM_VIVA,
    AuditObserver,
    CSV_Observer,
    NavFanObserver,
    Projection,
    Risk,
    StatisticalObserver,
    build_correlation_matrix,
    cholesky_decomposition,
    cv,
    mix_seed,
    ps,
)
from viva_adapter import (
    HAS_VIVA,
    FlowEngine,
    VivaFlowEngine,
    default_viva_start_year,
    summed_wealth_rates,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"

DEFAULT_RISK_MIX_PRESETS: dict[str, dict[str, float]] = {
    "safe": {"bonds": 80, "stocks": 20, "pmetal": 1, "crypto": 0, "real_estate": 0},
    "moderate": {"bonds": 45, "stocks": 45, "pmetal": 8, "crypto": 2, "real_estate": 0},
    "performance": {
        "bonds": 30,
        "stocks": 40,
        "pmetal": 5,
        "crypto": 5,
        "real_estate": 20,
    },
}

DEFAULT_RISK_PARAM = {
    "cash": [{"from_year": 1, "rv": "norm", "mu": 0.0, "sigma": 0.0}],
    "money_market": [{"from_year": 1, "rv": "norm", "mu": 0.5, "sigma": 4.0}],
    "bonds": [{"from_year": 1, "rv": "norm", "mu": 2.0, "sigma": 10.0}],
    "stocks": [{"from_year": 1, "rv": "norm", "mu": 6.5, "sigma": 20.0}],
    "crypto": [{"from_year": 1, "rv": "norm", "mu": 5.0, "sigma": 40.0}],
    "pmetal": [{"from_year": 1, "rv": "norm", "mu": 1.0, "sigma": 18.0}],
    "real_estate": [{"from_year": 1, "rv": "norm", "mu": 3.0, "sigma": 15.0}],
}

DEFAULT_RISK_CORRELATION: dict[tuple[str, str], float] = {
    ("money_market", "bonds"): 0.50,
    ("stocks", "bonds"): -0.20,
    ("stocks", "real_estate"): 0.30,
    ("bonds", "real_estate"): 0.10,
    ("stocks", "pmetal"): 0.05,
    ("stocks", "crypto"): 0.15,
}

DEFAULT_NEW_ASSET_RISK = {"from_year": 1, "rv": "norm", "mu": 5.0, "sigma": 15.0}


@dataclass
class SimulationConfig:
    initial_capital: str = "0"
    contributions: str = "0"
    withdrawals: str = "0"
    cash_buffer: str = "0"
    max_year: int = 10
    nb_projections: int = 100
    asset_catalog: AssetCatalog = field(default_factory=default_asset_catalog)
    risk_mix: dict[str, float] = field(
        default_factory=lambda: copy.deepcopy(DEFAULT_RISK_MIX_PRESETS["performance"])
    )
    risk_param: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: copy.deepcopy(DEFAULT_RISK_PARAM)
    )
    risk_correlation: dict[tuple[str, str], float] = field(
        default_factory=lambda: copy.deepcopy(DEFAULT_RISK_CORRELATION)
    )
    output_dir: Path = field(default_factory=lambda: DEFAULT_OUTPUT_DIR)
    viva_source: str | None = None
    contributions_from_period: int = 1
    contributions_to_period: int = 15
    withdrawals_from_period: int = 1
    withdrawals_to_period: int = 15
    rng_seed: int = 1
    inflation: object | None = None
    indexed_series: list = field(default_factory=list)
    wealth_rates: list = field(default_factory=list)
    tax: object | None = None
    contributions_with_inflation: bool = False
    contributions_rising: float | None = None
    withdrawals_with_inflation: bool = False
    withdrawals_rising: float | None = None


@dataclass
class RunResult:
    nav_observers: dict[str, StatisticalObserver]
    nav_fan: NavFanObserver
    output_csv: Path
    audit_path: Path


def default_config() -> SimulationConfig:
    config = SimulationConfig()
    sync_config_with_catalog(config)
    return config


def investable_asset_ids(catalog: AssetCatalog) -> list[str]:
    return catalog.investable_ids()


def return_model_asset_ids(catalog: AssetCatalog) -> list[str]:
    return catalog.return_model_ids()


def normalize_correlation_pair(
    left: str, right: str, asset_order: list[str]
) -> tuple[str, str]:
    if asset_order.index(left) <= asset_order.index(right):
        return left, right
    return right, left


def sync_config_with_catalog(config: SimulationConfig) -> None:
    """Sync the configuration with the asset catalog. this is used to ensure that the configuration is valid. It checks that the asset ids are valid and that the correlation matrix is valid."""
    catalog = config.asset_catalog
    catalog.validate()

    # Ensure that the risk mix is valid.
    valid_investable = set(catalog.investable_ids())
    config.risk_mix = {
        asset_id: weight
        for asset_id, weight in config.risk_mix.items()
        if asset_id in valid_investable
    }

    # Ensure that the risk parameters are valid.
    for asset_id in catalog.return_model_ids():
        if asset_id not in config.risk_param:
            config.risk_param[asset_id] = [copy.deepcopy(DEFAULT_NEW_ASSET_RISK)]

    # Ensure that the risk parameters are valid.
    for asset_id in list(config.risk_param.keys()):
        if asset_id not in catalog.ids:
            del config.risk_param[asset_id]

    # Ensure that the risk correlation is valid.
    asset_order = catalog.return_model_ids()
    valid_pairs = {
        normalize_correlation_pair(left, right, asset_order)
        for i, left in enumerate(asset_order)
        for right in asset_order[i + 1 :]
    }
    # Ensure that the risk correlation is valid.
    config.risk_correlation = {
        normalize_correlation_pair(left, right, asset_order): rho
        for (left, right), rho in config.risk_correlation.items()
        if left in catalog.ids
        and right in catalog.ids
        and normalize_correlation_pair(left, right, asset_order) in valid_pairs
    }


def validate_allocation(risk_mix: dict[str, float], catalog: AssetCatalog) -> None:
    investable = set(catalog.investable_ids())
    unknown = set(risk_mix.keys()) - investable
    if unknown:
        raise ValueError(
            f"Allocation includes unknown or non-investable assets: {', '.join(sorted(unknown))}"
        )
    total = sum(risk_mix.values())
    if abs(total - 100) > 0.01:
        raise ValueError(f"Asset allocation must sum to 100%, got {total:.1f}%")


def validate_correlation(
    risk_param: dict[str, list[dict[str, Any]]],
    correlations: dict[tuple[str, str], float],
) -> None:
    risk_classes = list(risk_param.keys())
    matrix = build_correlation_matrix(risk_classes, correlations)
    cholesky_decomposition(matrix)


def find_config_problems(config: SimulationConfig) -> list[Exception]:
    """
    Find problems with the configuration.
    Returns a list of exceptions that occurred during validation.
    """
    problems = []

    def v1():
        validate_allocation(config.risk_mix, config.asset_catalog)

    def v2():
        validate_correlation(config.risk_param, config.risk_correlation)

    for validator in [v1, v2]:
        try:
            validator()
        except ValueError as e:
            problems.append(e)

    return problems


def success_rate(observer: StatisticalObserver, threshold: float = 0.0) -> float:
    if not observer.values:
        return float("nan")
    successes = sum(1 for value in observer.values if value > threshold)
    return 100.0 * successes / len(observer.values)


def rate_below(observer: StatisticalObserver, threshold: float = 0.0) -> float:
    if not observer.values:
        return float("nan")
    matches = sum(1 for value in observer.values if value < threshold)
    return 100.0 * matches / len(observer.values)


STANDARD_CHART_YEARS = (1, 5, 10, 15)


def nav_observer_years(max_year: int) -> list[int]:
    years = {year for year in STANDARD_CHART_YEARS if year <= max_year}
    if max_year not in years:
        years.add(max_year)
    return sorted(years)


def _define_observers(
    simulation: Projection,
    config: SimulationConfig,
    audit_out,
) -> tuple[dict[str, StatisticalObserver], NavFanObserver]:
    """
    Define the observers for the simulation.
    simulation: the simulation to observe
    config: the configuration for the simulation
    audit_out: open text file handle for the audit log
    """

    nav: dict[str, StatisticalObserver] = {}
    nav_years = nav_observer_years(config.max_year)

    for year in nav_years:
        nav_observer = StatisticalObserver(
            quantity=lambda projection, **param: projection.ptf_eop.total_value(),
            condition=lambda projection, step, y=year, **params: (
                (projection.period == y) & (step == ps.EOP)
            ),
        )
        nav[f"Net Asset Value @ year {year:>2}"] = nav_observer
        simulation.registerObserver(nav_observer)

    nav_fan = NavFanObserver(config.max_year)
    simulation.registerObserver(nav_fan)

    audit_observer = AuditObserver(out=audit_out)
    simulation.registerObserver(audit_observer)

    csv_observer = CSV_Observer(str(config.output_dir / "output.csv"))
    simulation.registerObserver(csv_observer)

    return nav, nav_fan


def _call_progress_callback(
    callback: Callable[..., None] | None,
    current: int,
    total: int,
    nav_fan: NavFanObserver,
) -> None:
    if callback is None:
        return
    try:
        callback(current, total, nav_fan)
    except TypeError:
        callback(current, total)




def _positive_amount(amount: str) -> float:
    try:
        return max(cv(amount), 0.0)
    except ValueError:
        return 0.0


def _clamp_period_range(from_period: int, to_period: int, max_year: int) -> tuple[int, int]:
    from_p = max(1, min(int(from_period), max_year))
    to_p = max(from_p, min(int(to_period), max_year))
    return from_p, to_p


def _growth_clause(with_inflation: bool, rising: float | None) -> str:
    if with_inflation and rising is not None:
        raise ValueError("a flow uses either inflation or a fixed growth rate")
    if with_inflation:
        return ", with inflation"
    if rising is not None:
        return f", rising {rising:g}% per year"
    return ""


def _compose_flow_engine_source(config: SimulationConfig) -> str:
    """Build a Viva program from flat flows, period ranges, and optional extra source."""
    lines: list[str] = []

    if _positive_amount(config.contributions) > 0:
        from_p, to_p = _clamp_period_range(
            config.contributions_from_period,
            config.contributions_to_period,
            config.max_year,
        )
        lines.append(
            "flow: contributions, "
            f"{config.contributions.strip()} per year, "
            f"from year {from_p}, "
            f"to year {to_p}"
            + _growth_clause(config.contributions_with_inflation, config.contributions_rising)
        )

    if _positive_amount(config.withdrawals) > 0:
        from_p, to_p = _clamp_period_range(
            config.withdrawals_from_period,
            config.withdrawals_to_period,
            config.max_year,
        )
        withdrawal_amount = config.withdrawals.strip().lstrip("-")
        lines.append(
            "flow: withdrawals, "
            f"-{withdrawal_amount} per year, "
            f"from year {from_p}, "
            f"to year {to_p}"
            + _growth_clause(config.withdrawals_with_inflation, config.withdrawals_rising)
        )

    extra = (config.viva_source or "").strip()
    if extra:
        lines.append(extra)

    if not lines:
        lines.append(f"flow: none, 0 per year, for {config.max_year} years")

    return "\n".join(lines)


def _build_flow_engine(config: SimulationConfig) -> FlowEngine:
    if not HAS_VIVA:
        raise ImportError(
            "Viva cash-flow model is configured but viva is not installed. "
            "Install with: pip install -r requirements.txt"
        )
    viva_source = _compose_flow_engine_source(config)
    flow_engine = VivaFlowEngine.build(
        viva_source,
        start_year=default_viva_start_year(),
        horizon_years=config.max_year,
    )
    return flow_engine


class PythonSimulationJob:
    """Resumable Monte Carlo job (GUI advances in batches so Cancel/Close stay live)."""

    def __init__(self, config: SimulationConfig) -> None:
        sync_config_with_catalog(config)
        config.asset_catalog.validate()
        validate_allocation(config.risk_mix, config.asset_catalog)
        validate_correlation(config.risk_param, config.risk_correlation)

        config.output_dir.mkdir(exist_ok=True)

        distributions = Risk.buildRisks(
            config.risk_param,
            max_year=config.max_year,
            asset_names=config.asset_catalog.name_map(),
        )

        self.config = config
        self.engine_name = "Python"
        self.engine = _build_flow_engine(config)
        self.flows0 = [0.0] * config.max_year
        self.nb_projections = int(config.nb_projections)
        self.completed = 0
        self._closed = False

        self.simulation = Projection(
            initial_capital=config.initial_capital,
            flows=self.flows0,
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
        self._stack = ExitStack()
        self.audit_path = config.output_dir / "audit.txt"
        self._audit_out = self._stack.enter_context(open(self.audit_path, mode="w", encoding="utf-8"))  # noqa: SIM115
        self.nav, self.nav_fan = _define_observers(
            self.simulation, config, self._audit_out
        )

    def _flows_for_path(self, index: int, flow_structure) -> list[float]:
        from inflation import joint_cholesky, scaled_flows, validate_inflation

        params = self.config.inflation
        indexed = list(flow_structure.indexed)
        if params is None and not indexed:
            self.simulation.correlated_returns.clear_joint()
            return list(flow_structure.flows)
        if params is not None:
            validate_inflation(params)
        asset_ids = list(self.config.risk_param.keys())
        projection_id = index + 1
        if params is not None and params.correlated():
            self.simulation.correlated_returns.use_joint(
                joint_cholesky(asset_ids, self.config.risk_correlation, params),
                mix_seed(self.config.rng_seed, STREAM_INFLATION, projection_id),
            )
        else:
            self.simulation.correlated_returns.clear_joint()
        return scaled_flows(
            list(flow_structure.flows),
            indexed,
            params,
            rng_seed=self.config.rng_seed,
            projection_id=projection_id,
            asset_ids=asset_ids,
            asset_correlation=self.config.risk_correlation,
        )

    def run_batch(
        self,
        batch_size: int,
        progress_callback: Callable[..., None] | None = None,
    ) -> str:
        """Run up to ``batch_size`` more projections. Returns ``running`` or ``done``."""
        if self._closed:
            raise RuntimeError("SimulationJob is closed")
        batch_size = max(batch_size, 1)
        target = min(self.completed + batch_size, self.nb_projections)
        while self.completed < target:
            idx = self.completed
            if self.engine is not None:
                flow_structure = self.engine.draw_flows(
                    seed=mix_seed(self.config.rng_seed, STREAM_VIVA, idx + 1)
                )
                self.simulation.set_flows(self._flows_for_path(idx, flow_structure))
                self.simulation.set_wealth_rates(
                    summed_wealth_rates(flow_structure.wealth, flow_structure.horizon_years)
                )
            else:
                self.simulation.set_flows(self.flows0)
                self.simulation.set_wealth_rates(self.flows0)
            self.simulation.run(idx + 1)
            self.completed += 1
            _call_progress_callback(
                progress_callback,
                self.completed,
                self.nb_projections,
                self.nav_fan,
            )
        return "done" if self.completed >= self.nb_projections else "running"

    def result(self) -> RunResult:
        return RunResult(
            nav_observers=self.nav,
            nav_fan=self.nav_fan,
            output_csv=self.config.output_dir / "output.csv",
            audit_path=self.audit_path,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stack.close()


def run_simulation_python(
    config: SimulationConfig,
    progress_callback: Callable[..., None] | None = None,
) -> RunResult:
    """Run the projection loop in Python. Kept so the Rust engine can be checked against it."""
    job = PythonSimulationJob(config)
    try:
        job.run_batch(job.nb_projections, progress_callback)
        return job.result()
    finally:
        job.close()


class SimulationJob:
    """Monte Carlo job backed by the Rust engine.

    ``run_batch`` runs the next slice and reports progress. The GUI redraws
    the bar and charts between slices.
    """

    def __init__(self, config: SimulationConfig) -> None:
        sync_config_with_catalog(config)
        config.asset_catalog.validate()
        validate_allocation(config.risk_mix, config.asset_catalog)
        validate_correlation(config.risk_param, config.risk_correlation)
        config.output_dir.mkdir(parents=True, exist_ok=True)

        self.config = config
        self.engine_name = "Rust"
        self.nb_projections = int(config.nb_projections)
        self.completed = 0
        self._closed = False
        self._result: RunResult | None = None
        self._flows: list[float] | list[list[float]] | None = None
        self._outputs_started = False
        self.nav: dict[str, StatisticalObserver] = {}
        self.nav_fan = NavFanObserver(config.max_year)
        self.audit_path = config.output_dir / "audit.txt"

    def _slice_flows(self, start: int, count: int) -> list[float] | list[list[float]]:
        if self._flows is None:
            from rust_engine import prepare_flows

            self._flows = prepare_flows(self.config)
        flows = self._flows
        if flows and isinstance(flows[0], list):
            return flows[start : start + count]
        return flows

    def _start_output_files(self) -> None:
        if self._outputs_started:
            return
        csv_path = self.config.output_dir / "output.csv"
        csv_path.write_text(
            "simulation,period,variable,risk,value\n",
            encoding="utf-8",
        )
        self.audit_path.write_text(
            f"rng_seed={int(self.config.rng_seed)} "
            f"projections={self.nb_projections} "
            f"years={int(self.config.max_year)}\n",
            encoding="utf-8",
        )
        self._outputs_started = True

    def run_batch(
        self,
        batch_size: int,
        progress_callback: Callable[..., None] | None = None,
    ) -> str:
        """Run the next ``batch_size`` projections in Rust. Returns ``running`` or ``done``."""
        if self._closed:
            raise RuntimeError("SimulationJob is closed")
        if self.completed >= self.nb_projections:
            return "done"
        count = min(max(int(batch_size), 1), self.nb_projections - self.completed)
        start = self.completed
        self._start_output_files()
        from rust_engine import run_simulation_rust

        engine_progress = False

        def on_engine_progress(done: int, _slice_total: int) -> None:
            nonlocal engine_progress
            engine_progress = True
            _call_progress_callback(
                progress_callback,
                start + int(done),
                self.nb_projections,
                self.nav_fan,
            )

        partial = run_simulation_rust(
            self.config,
            write_outputs=True,
            start_projection=start,
            projection_count=count,
            append_outputs=True,
            flows=self._slice_flows(start, count),
            progress_callback=on_engine_progress if progress_callback else None,
        )
        for year, values in partial.nav_fan.values_by_year.items():
            self.nav_fan.values_by_year[year].extend(values)
        for name, observer in partial.nav_observers.items():
            stored = self.nav.get(name)
            if stored is None:
                self.nav[name] = observer
            else:
                stored.values.extend(observer.values)
                stored._reset_moment_data()
        self.completed += count
        if self.completed >= self.nb_projections:
            self._result = RunResult(
                nav_observers=self.nav,
                nav_fan=self.nav_fan,
                output_csv=self.config.output_dir / "output.csv",
                audit_path=self.audit_path,
            )
        if not engine_progress:
            _call_progress_callback(
                progress_callback,
                self.completed,
                self.nb_projections,
                self.nav_fan,
            )
        return "done" if self.completed >= self.nb_projections else "running"

    def result(self) -> RunResult:
        if self._result is not None:
            return self._result
        return RunResult(
            nav_observers=self.nav,
            nav_fan=self.nav_fan,
            output_csv=self.config.output_dir / "output.csv",
            audit_path=self.audit_path,
        )

    def close(self) -> None:
        self._closed = True


def active_engine_name() -> str:
    """``Rust`` when its library loads, otherwise ``Python``."""
    from rust_engine import rust_engine_available

    return "Rust" if rust_engine_available() else "Python"


def make_simulation_job(config: SimulationConfig, engine_preference: str|None = None) -> PythonSimulationJob | SimulationJob:
    """Start a job on the Rust engine, or on Python when Rust is unavailable."""
    Job = SimulationJob if ((engine_preference == "Rust" or engine_preference is None) and active_engine_name() == "Rust") else PythonSimulationJob
    return Job(config)


def run_simulation(
    config: SimulationConfig,
    progress_callback: Callable[..., None] | None = None, engine_preference: str|None = None
) -> RunResult:
    """
    Run a simulation. Uses the Rust engine when its library loads, and the
    Python engine otherwise.
    config: the configuration for the simulation
    progress_callback: called after the run, with the finished fan chart
    """
    job = make_simulation_job(config, engine_preference)
    job.run_batch(job.nb_projections, progress_callback)
    return job.result()
