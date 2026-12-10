# finproj - adapter between Viva cash-flow models and finproj projections
# Copyright (C) 2025-2026 Alex Scherer
#
# Viva (https://github.com/ajmscherer/viva) is an optional dependency installed
# via requirements.txt. Deterministic flows are MIT-licensed; probabilistic
# features require a Viva Pro license after the 30-day evaluation period.

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

try:
    import viva

    HAS_VIVA = True
except ImportError:
    HAS_VIVA = False


@dataclass(frozen=True)
class IndexedFlow:
    """Base amounts of one inflation-indexed stream. The engine applies the path."""

    name: str
    start_index: int
    bases: tuple[float, ...]


@dataclass(frozen=True)
class WealthFlow:
    """One percentage-of-wealth stream. ``rates`` are signed fractions of opening value."""

    name: str
    rates: tuple[float, ...]


@dataclass(frozen=True)
class FlowStructure:
    flows: list[float]
    audit: dict[str, list[float]]
    start_year: int
    horizon_years: int
    seed: int
    indexed: tuple[IndexedFlow, ...] = ()
    wealth: tuple[WealthFlow, ...] = ()


def summed_wealth_rates(wealth: tuple[WealthFlow, ...], years: int) -> list[float]:
    """One fraction per year. Every wealth-linked flow shares the same opening value."""
    rates = [0.0] * years
    for series in wealth:
        for index, rate in enumerate(series.rates):
            if 0 <= index < years:
                rates[index] += rate
    return rates


class FlowEngine:
    def __init__(self, start_year: int, horizon_years: int):
        self.start_year = start_year
        self.horizon_years = horizon_years

    @staticmethod
    def build(source: str, start_year: int, horizon_years: int) -> FlowEngine:
        raise NotImplementedError("Not implemented")

    def draw_flows(self, seed: int) -> FlowStructure:
        raise NotImplementedError("Not implemented")


class VivaFlowEngine(FlowEngine):
    def __init__(
        self, viva_engine: viva.FlowEngine, start_year: int, horizon_years: int
    ):
        super().__init__(start_year, horizon_years)
        self.viva_engine = viva_engine

    @staticmethod
    def build(source: str, start_year: int, horizon_years: int) -> FlowEngine:
        if not HAS_VIVA:
            raise ImportError(
                "viva is not installed. Install GUI dependencies with "
                "pip install -r requirements.txt"
            )
        from viva import generateFlowEngine

        engine = generateFlowEngine(
            source, start_year=start_year, horizon_years=horizon_years
        )
        result = VivaFlowEngine(engine, start_year, horizon_years)
        return result

    def draw_flows(self, seed: int) -> FlowStructure:

        vflows = self.viva_engine.drawFlows(seed=seed)

        amoount_key = "amount"
        date_key = "date"
        name_key = "name"
        currency_key = "currency"
        currency = {flow[currency_key] for flow in vflows}
        if len(currency) > 1:
            raise ValueError("Multiple currencies are not supported")

        wealth_rows = [flow for flow in vflows if flow.get("basis") == "wealth"]
        settled = [
            flow
            for flow in vflows
            if flow.get("index") != "inflation" and flow.get("basis") != "wealth"
        ]
        indexed_rows = [flow for flow in vflows if flow.get("index") == "inflation"]

        flows = []
        for year in range(self.horizon_years):
            year_flows = [
                flow[amoount_key]
                for flow in settled
                if flow[date_key].year == self.start_year + year
            ]
            flows.append(sum(year_flows))

        dollar_rows = settled + indexed_rows
        seen: list[str] = []
        for flow in dollar_rows:
            name = flow[name_key]
            if name not in seen:
                seen.append(name)
        audit = {}
        for name in seen:
            audit[name] = []
            for year in range(self.horizon_years):
                year_flows = [
                    flow[amoount_key]
                    for flow in settled
                    if flow[date_key].year == self.start_year + year
                    and flow[name_key] == name
                ]
                audit[name].append(sum(year_flows))
            if name not in {row[name_key] for row in indexed_rows}:
                continue
            for year in range(self.horizon_years):
                year_flows = [
                    flow[amoount_key]
                    for flow in indexed_rows
                    if flow[date_key].year == self.start_year + year
                    and flow[name_key] == name
                ]
                audit[name][year] += sum(year_flows)

        grouped: dict[tuple[str, int], list[float]] = {}
        for flow in indexed_rows:
            series_start = int(flow.get("series_start", flow[date_key].year))
            key = (flow[name_key], series_start)
            bases = grouped.get(key)
            if bases is None:
                bases = [0.0] * self.horizon_years
                grouped[key] = bases
            index = flow[date_key].year - self.start_year
            if 0 <= index < self.horizon_years:
                bases[index] += flow[amoount_key]

        indexed = tuple(
            IndexedFlow(
                name=name,
                start_index=series_start - self.start_year,
                bases=tuple(bases),
            )
            for (name, series_start), bases in grouped.items()
        )

        wealth_rates: dict[str, list[float]] = {}
        wealth_order: list[str] = []
        for flow in wealth_rows:
            name = flow[name_key]
            slots = wealth_rates.get(name)
            if slots is None:
                slots = [0.0] * self.horizon_years
                wealth_rates[name] = slots
                wealth_order.append(name)
            index = flow[date_key].year - self.start_year
            if 0 <= index < self.horizon_years:
                slots[index] += float(flow["rate"])
        wealth = tuple(
            WealthFlow(name=name, rates=tuple(wealth_rates[name])) for name in wealth_order
        )

        flow_structure = FlowStructure(
            flows=flows,
            audit=audit,
            start_year=self.start_year,
            horizon_years=self.horizon_years,
            seed=seed,
            indexed=indexed,
            wealth=wealth,
        )

        return flow_structure


def default_viva_start_year() -> int:
    return datetime.now().astimezone().year
