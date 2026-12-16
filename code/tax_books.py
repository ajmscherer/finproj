"""Three tax segments inside one portfolio year.

Rebalancing stays inside a segment. Rates of zero and a fully taxable book
follow the same year as one portfolio.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum


class ys(str, Enum):
    """One portfolio checkpoint inside the year, in order."""

    BOP = "bop"
    HELD = "held"
    MIXED = "mixed"
    MARKET = "market"
    MOVED = "moved"
    FINISHED = "finished"


class TaxSegment(IntEnum):
    """One tax sleeve. The value is that sleeve's index in a book's lines."""

    TAXABLE = 0
    TAX_DEFERRED = 1
    TAX_FREE = 2


def _total(lines: list[float]) -> float:
    """Sum the lines of a portfolio."""
    return sum(lines)


def _grow(balance: float, rate: float) -> float:
    return balance * max(0.0, 1.0 + rate)


def _clone(lines: list[float]) -> list[float]:
    return list(lines)


def _rebalance(lines: list[float], mix: list[tuple[int, float]]) -> None:
    if not mix:
        return
    value = 0.0
    weight = 0.0
    for index, mix_weight in mix:
        value += lines[index]
        weight += mix_weight
    if weight == 0.0:
        return
    for index, mix_weight in mix:
        lines[index] = value * mix_weight / weight


def _clip_rate(value: float) -> float:
    """Clip a rate to 0.0 or 0.99."""
    if value <= 0:
        return 0.0
    if value >= 0.99:
        return 0.99
    return value


@dataclass
class TaxSpec:
    """Rates and yields are fractions of 1. Shares are taxable, deferred, tax-free."""

    yield_income_tax_rate: float
    capital_gain_tax: float
    yields: list[float]
    shares: list[tuple[float, float, float]]
    basis_ratio: list[float]

    def active(self) -> bool:
        if self.yield_income_tax_rate > 0 or self.capital_gain_tax > 0:
            return True
        if any(value > 0 for value in self.yields):
            return True
        for taxable, deferred, free in self.shares:
            if deferred > 0 or free > 0:
                return True
        return any(ratio != 1 for ratio in self.basis_ratio)


@dataclass
class TaxInput:
    """Asset-id form of TaxSpec, stored on a simulation config."""

    ordinary: float = 0.0
    gains: float = 0.0
    yields: dict[str, float] = field(default_factory=dict)
    shares: dict[str, tuple[float, float, float]] = field(default_factory=dict)
    basis_ratio: dict[str, float] = field(default_factory=dict)

    def active(self) -> bool:
        if self.ordinary > 0 or self.gains > 0:
            return True
        if any(value > 0 for value in self.yields.values()):
            return True
        for taxable, deferred, free in self.shares.values():
            if deferred > 0 or free > 0:
                return True
        return any(ratio != 1 for ratio in self.basis_ratio.values())

    def for_ids(self, ids: list[str]) -> TaxSpec:
        shares = []
        yields = []
        ratios = []
        for asset_id in ids:
            taxable, deferred, free = self.shares.get(asset_id, (1.0, 0.0, 0.0))
            shares.append((float(taxable), float(deferred), float(free)))
            yields.append(float(self.yields.get(asset_id, 0.0)))
            ratios.append(float(self.basis_ratio.get(asset_id, 1.0)))
        return TaxSpec(float(self.ordinary), float(self.gains), yields, shares, ratios)


@dataclass
class YearSnap:
    """A snapshot of the portfolio at the end of a year."""

    bop: list[float]
    ptf1: list[float]
    ptf2: list[float]
    ptf3: list[float]
    ptf4: list[float]
    ptf5: list[float]
    contributions: float
    withdrawals: float
    cash_depletion: float
    shortfall: float
    available_after: float
    cash_replenishment: float
    gain: float
    tax: float
    yield_tax: float
    rebalance_tax: float
    ordinary_tax: float
    yield_base: float
    ordinary_base: float
    gain_base: float
    tax_basis: float
    segment_value: dict[TaxSegment, float]
    # Taxable value the yield was applied to, and the income, one entry per asset.
    yield_amount: list[float]
    yield_income: list[float]


@dataclass
class TaxBooks:
    """A collection of tax books for a portfolio."""

    lines: list[list[float]]
    basis: list[float]
    targets: list[list[tuple[int, float]]]
    buffers: list[float]
    liquidity: int
    shortfall: int
    replenishment: int
    spec: TaxSpec

    @classmethod
    def open(
        cls,
        start: list[float],
        rebalance_mix: list[tuple[int, float]],
        spec: TaxSpec,
        liquidity: int,
        shortfall: int,
        replenishment: int,
    ) -> TaxBooks:
        """Open a collection of tax books for a portfolio."""
        n_assets = len(start)
        lines = [[0.0] * n_assets for _ in TaxSegment]
        basis = [0.0] * n_assets
        for index, value in enumerate(start):
            taxable, deferred, free = _shares(spec, index)
            lines[TaxSegment.TAXABLE][index] = value * taxable
            lines[TaxSegment.TAX_DEFERRED][index] = value * deferred
            lines[TaxSegment.TAX_FREE][index] = value * free
            ratio = spec.basis_ratio[index] if index < len(spec.basis_ratio) else 1.0
            basis[index] = lines[TaxSegment.TAXABLE][index] * ratio
        targets = [_target(rebalance_mix, spec, segment) for segment in TaxSegment]
        buffers = [
            segment[liquidity] if liquidity < n_assets else 0.0 for segment in lines
        ]
        return cls(
            lines, basis, targets, buffers, liquidity, shortfall, replenishment, spec
        )


def _shares(spec: TaxSpec, index: int) -> tuple[float, float, float]:
    """Get the shares of the portfolio for an asset."""
    if index >= len(spec.shares):
        return 1.0, 0.0, 0.0
    taxable, deferred, free = spec.shares[index]
    total = taxable + deferred + free
    if total <= 0:
        return 1.0, 0.0, 0.0
    return taxable / total, deferred / total, free / total


def _target(
    mix: list[tuple[int, float]], spec: TaxSpec, segment: TaxSegment
) -> list[tuple[int, float]]:
    weights: list[tuple[int, float]] = []
    for index, weight in mix:
        scaled = weight * _shares(spec, index)[segment]
        if scaled > 0:
            weights.append((index, scaled))
    return weights


def _pre_return(
    lines: list[float],
    flow: float,
    liquidity: int,
    shortfall: int,
    mix: list[tuple[int, float]],
) -> tuple[list[float], list[float], list[float], float, float, float, float]:
    """Pre-return calculations."""
    contributions = max(flow, 0.0)
    withdrawals = max(-flow, 0.0)
    bop = _clone(lines)
    bop[liquidity] += contributions
    depletion = min(withdrawals, max(bop[liquidity], 0.0))
    gap = withdrawals - depletion
    held = _clone(bop)
    held[liquidity] -= depletion
    held[shortfall] -= gap
    mixed = _clone(held)
    _rebalance(mixed, mix)
    return bop, held, mixed, contributions, withdrawals, depletion, gap


def _sale_tax(
    before: list[float], after: list[float], basis: list[float], gains: float
) -> tuple[float, list[float], float]:
    tax = 0.0
    base = 0.0
    updated = list(basis)
    for index, start in enumerate(before):
        sold = start - after[index]
        if sold <= 1e-12 or start <= 1e-12:
            continue
        fraction = min(1.0, sold / start)
        gain = fraction * (start - basis[index])
        if gain > 0:
            tax += gains * gain
            base += gain
        updated[index] = basis[index] * (1.0 - fraction)
    return tax, updated, base


def _realize(
    before: list[float], after: list[float], basis: list[float]
) -> tuple[list[float], float]:
    """A sale realizes its gain or loss. A purchase takes basis equal to the amount paid."""
    updated = list(basis)
    realized = 0.0
    for index, end in enumerate(after):
        start = before[index] if index < len(before) else 0.0
        delta = end - start
        if delta < -1e-9 and start > 1e-12:
            fraction = min(1.0, -delta / start)
            removed = updated[index] * fraction
            realized += start * fraction - removed
            updated[index] -= removed
        elif delta > 1e-9:
            updated[index] += delta
    return updated, realized


def _transfer_basis(
    before: list[float], after: list[float], basis: list[float]
) -> list[float]:
    updated = list(basis)
    released = 0.0
    increases: list[tuple[int, float]] = []
    for index, end in enumerate(after):
        delta = end - before[index]
        if delta < -1e-9 and before[index] > 1e-12:
            fraction = min(1.0, -delta / before[index])
            released += updated[index] * fraction
            updated[index] *= 1.0 - fraction
        elif delta > 1e-9:
            increases.append((index, delta))
    added = sum(amount for _, amount in increases)
    if added > 0:
        for index, amount in increases:
            updated[index] += released * amount / added
    return updated


def _apply_yield(
    lines: list[float],
    basis: list[float],
    yields: list[float],
    ordinary: float,
) -> tuple[list[float], list[float], float, float, list[float], list[float]]:
    updated = list(lines)
    updated_basis = list(basis)
    amounts = [0.0] * len(lines)
    incomes = [0.0] * len(lines)
    tax = 0.0
    base = 0.0
    for asset_index, yield_rate in enumerate(yields):
        if asset_index >= len(updated) or yield_rate <= 0 or updated[asset_index] <= 0:
            continue
        income = updated[asset_index] * yield_rate
        amounts[asset_index] = updated[asset_index]
        incomes[asset_index] = income
        paid = min(updated[asset_index], ordinary * income)
        updated[asset_index] -= paid
        updated_basis[asset_index] += income
        tax += paid
        base += income
    return updated, updated_basis, tax, base, amounts, incomes


def _net_of(books: TaxBooks, segment: TaxSegment, gross: float) -> float:
    if gross <= 0:
        return 0.0
    if segment == TaxSegment.TAX_DEFERRED:
        return gross * (1.0 - _clip_rate(books.spec.yield_income_tax_rate))
    if segment == TaxSegment.TAX_FREE or books.spec.capital_gain_tax <= 0:
        return gross
    _bop, held, _mixed, _contributions, _withdrawals, _depletion, _gap = _pre_return(
        books.lines[segment], -gross, books.liquidity, books.shortfall, []
    )
    tax, _basis, _gain = _sale_tax(
        books.lines[segment], held, books.basis, _clip_rate(books.spec.capital_gain_tax)
    )
    return gross - tax


def _gross_for(
    books: TaxBooks, segment: TaxSegment, need: float, allow_negative: bool
) -> float:
    if need <= 1e-8:
        return 0.0
    value = max(_total(books.lines[segment]), 0.0)
    if segment == TaxSegment.TAX_DEFERRED and books.spec.yield_income_tax_rate > 0:
        gross = need / (1.0 - _clip_rate(books.spec.yield_income_tax_rate))
    elif segment == TaxSegment.TAXABLE and books.spec.capital_gain_tax > 0:
        low = need
        high = need / (1.0 - _clip_rate(books.spec.capital_gain_tax))
        for _ in range(48):
            mid = (low + high) / 2.0
            if _net_of(books, segment, mid) >= need - 1e-6:
                high = mid
            else:
                low = mid
        gross = high
    else:
        gross = need
    if not allow_negative:
        gross = min(gross, value)
    return gross


# One cent stays in the taxable sleeve after its own income tax and gains tax,
# when a later sleeve can take the rest of the spending.
_TAXABLE_KEEP = 0.01


def _taxable_after_tax(books: TaxBooks, returns: list[float], gross: float) -> float:
    """Taxable sleeve value after withdrawing `gross` and paying this year's taxes."""
    segment = TaxSegment.TAXABLE
    basis = list(books.basis)
    bop, held, mixed, _contributions, _withdrawals, _depletion, _gap = _pre_return(
        books.lines[segment],
        -gross,
        books.liquidity,
        books.shortfall,
        books.targets[segment],
    )
    _paid, basis, _sold = _sale_tax(
        bop, held, basis, _clip_rate(books.spec.capital_gain_tax)
    )
    basis, realized = _realize(held, mixed, basis)
    market = [
        _grow(value, returns[index] if index < len(returns) else 0.0)
        for index, value in enumerate(mixed)
    ]
    market_gain = _total(market) - _total(mixed)
    grown, basis, _paid, _income, _amounts, _incomes = _apply_yield(
        market,
        basis,
        books.spec.yields,
        _clip_rate(books.spec.yield_income_tax_rate),
    )
    if market_gain >= 0.0:
        refill = min(books.buffers[segment] - grown[books.liquidity], market_gain)
        moved = _clone(grown)
        moved[books.liquidity] += refill
        moved[books.replenishment] -= refill
        finished = _clone(moved)
        _rebalance(finished, books.targets[segment])
        basis, refill_pnl = _realize(grown, moved, basis)
        basis, trade_pnl = _realize(moved, finished, basis)
        realized += refill_pnl + trade_pnl
    else:
        finished = _clone(grown)
    paid = _clip_rate(books.spec.capital_gain_tax) * max(realized, 0.0)
    if paid > 0.0:
        finished[books.liquidity] -= paid
    return _total(finished)


def _taxable_room(books: TaxBooks, returns: list[float]) -> float:
    """Largest taxable withdrawal that leaves the sleeve able to pay its taxes."""
    value = max(_total(books.lines[TaxSegment.TAXABLE]), 0.0)
    keep = min(_TAXABLE_KEEP, value)
    if value <= 0.0 or _taxable_after_tax(books, returns, 0.0) < keep:
        return 0.0
    if _taxable_after_tax(books, returns, value) >= keep:
        return value
    low = 0.0
    high = value
    for _ in range(48):
        mid = (low + high) / 2.0
        if _taxable_after_tax(books, returns, mid) >= keep:
            low = mid
        else:
            high = mid
    if _taxable_after_tax(books, returns, low) < keep:
        return 0.0
    return low


def _route(books: TaxBooks, flow: float, returns: list[float]) -> list[float]:
    """Route a flow through the tax books."""
    if flow >= 0:
        return [flow, 0.0, 0.0]
    need = -flow
    grosses = [0.0 for _ in TaxSegment]
    active = [
        segment
        for segment, lines in zip(TaxSegment, books.lines)
        if _total(lines) > 1e-8
    ]
    if not active:
        active = [TaxSegment.TAXABLE]
    last = active[-1]
    for segment in active:
        if need <= 1e-6:
            break
        gross = _gross_for(books, segment, need, segment == last)
        if segment == TaxSegment.TAXABLE and segment != last:
            gross = min(gross, _taxable_room(books, returns))
        grosses[segment] = gross
        need -= _net_of(books, segment, gross)
    if need > 1e-4:
        grosses[TaxSegment.TAXABLE] += _gross_for(
            books, TaxSegment.TAXABLE, need, True
        )
    return [-amount for amount in grosses]


def _add(into: list[float], lines: list[float]) -> None:
    """Add lines to into."""
    for index, value in enumerate(lines):
        into[index] += value


def _blank(n_assets: int) -> list[float]:
    """One zero per asset."""
    return [0.0] * n_assets


def advance_books(books: TaxBooks, flow: float, returns: list[float]) -> YearSnap:
    """Advance the tax books for one year. `returns` are decimal rates, already floored at -100%."""
    n_assets = len(books.lines[TaxSegment.TAXABLE])
    flows = _route(books, flow, returns)
    stages = {stage: _blank(n_assets) for stage in ys}
    contributions = 0.0
    withdrawals = 0.0
    depletion = 0.0
    gap = 0.0
    replenished = 0.0
    gain = 0.0
    sale_tax = 0.0
    yield_tax = 0.0
    rebalance_tax = 0.0
    ordinary_tax = 0.0
    yield_base = 0.0
    ordinary_base = 0.0
    gain_base = 0.0
    yield_amounts = _blank(n_assets)
    yield_incomes = _blank(n_assets)

    for segment in TaxSegment:
        segment_flow = flows[segment]
        asset_lines = books.lines[segment]
        incoming = max(segment_flow, 0.0)
        outgoing = max(-segment_flow, 0.0)
        if incoming > 0 and segment == TaxSegment.TAXABLE:
            books.basis[books.liquidity] += incoming

        # Pre-return calculations.
        segment_stage: dict[ys, list[float]] = {}
        (
            segment_stage[ys.BOP],
            segment_stage[ys.HELD],
            segment_stage[ys.MIXED],
            _contributions,
            _withdrawals,
            taken,
            short,
        ) = _pre_return(
            asset_lines,
            segment_flow,
            books.liquidity,
            books.shortfall,
            books.targets[segment],
        )
        contributions += incoming
        withdrawals += outgoing
        depletion += taken
        gap += short
        if segment == TaxSegment.TAXABLE and outgoing > 0:
            paid, books.basis, sold = _sale_tax(
                segment_stage[ys.BOP],
                segment_stage[ys.HELD],
                books.basis,
                _clip_rate(books.spec.capital_gain_tax),
            )
            sale_tax += paid
            gain_base += sold
        elif segment == TaxSegment.TAX_DEFERRED and outgoing > 0:
            ordinary_base += outgoing
            ordinary_tax += outgoing * _clip_rate(books.spec.yield_income_tax_rate)
        realized = 0.0
        if segment == TaxSegment.TAXABLE:
            books.basis, pnl = _realize(
                segment_stage[ys.HELD],
                segment_stage[ys.MIXED],
                books.basis,
            )
            realized += pnl

        # Market growth.
        segment_stage[ys.MARKET] = [
            _grow(value, returns[asset_index] if asset_index < len(returns) else 0.0)
            for asset_index, value in enumerate(segment_stage[ys.MIXED])
        ]
        market_gain = (
            _total(segment_stage[ys.MARKET]) - _total(segment_stage[ys.MIXED])
        )
        gain += market_gain
        grown = segment_stage[ys.MARKET]
        if segment == TaxSegment.TAXABLE:
            grown, books.basis, paid, income, yield_amounts, yield_incomes = (
                _apply_yield(
                    grown, books.basis, books.spec.yields, _clip_rate(books.spec.yield_income_tax_rate)
                )
            )
            yield_tax += paid
            yield_base += income
        if market_gain >= 0.0:
            refill = min(books.buffers[segment] - grown[books.liquidity], market_gain)
            segment_stage[ys.MOVED] = _clone(grown)
            segment_stage[ys.MOVED][books.liquidity] += refill
            segment_stage[ys.MOVED][books.replenishment] -= refill
            segment_stage[ys.FINISHED] = _clone(segment_stage[ys.MOVED])
            _rebalance(segment_stage[ys.FINISHED], books.targets[segment])
            if segment == TaxSegment.TAXABLE:
                books.basis, refill_pnl = _realize(
                    grown, segment_stage[ys.MOVED], books.basis
                )
                books.basis, trade_pnl = _realize(
                    segment_stage[ys.MOVED],
                    segment_stage[ys.FINISHED],
                    books.basis,
                )
                realized += refill_pnl + trade_pnl
            replenished += refill
        else:
            segment_stage[ys.MOVED] = grown
            segment_stage[ys.FINISHED] = _clone(grown)
        if segment == TaxSegment.TAXABLE:
            taxed = max(realized, 0.0)
            gain_base += taxed
            paid = _clip_rate(books.spec.capital_gain_tax) * taxed
            if paid > 0.0:
                segment_stage[ys.FINISHED][books.liquidity] -= paid
                books.basis[books.liquidity] -= paid
                rebalance_tax += paid
                sale_tax += paid
        books.lines[segment] = segment_stage[ys.FINISHED]
        for stage in ys:
            _add(stages[stage], segment_stage[stage])

    return YearSnap(
        bop=stages[ys.BOP],
        ptf1=stages[ys.HELD],
        ptf2=stages[ys.MIXED],
        ptf3=stages[ys.MARKET],
        ptf4=stages[ys.MOVED],
        ptf5=stages[ys.FINISHED],
        contributions=contributions,
        withdrawals=withdrawals,
        cash_depletion=depletion,
        shortfall=gap,
        available_after=stages[ys.BOP][books.liquidity] - depletion,
        cash_replenishment=replenished,
        gain=gain,
        tax=sale_tax + ordinary_tax + yield_tax,
        yield_tax=yield_tax,
        rebalance_tax=rebalance_tax,
        ordinary_tax=ordinary_tax,
        yield_base=yield_base,
        ordinary_base=ordinary_base,
        gain_base=gain_base,
        tax_basis=sum(books.basis),
        segment_value={segment: sum(books.lines[segment]) for segment in TaxSegment},
        yield_amount=yield_amounts,
        yield_income=yield_incomes,
    )


def plain_year(
    lines: list[float],
    flow: float,
    returns: list[float],
    cash_buffer: float,
    rebalance_mix: list[tuple[int, float]],
    liquidity: int,
    shortfall: int,
    replenishment: int,
) -> list[float]:
    """One portfolio with no tax. A fully taxable zero-rate book must match this."""
    spec = TaxSpec(
        0.0, 0.0, [0.0] * len(lines), [(1.0, 0.0, 0.0)] * len(lines), [1.0] * len(lines)
    )
    books = TaxBooks.open(
        lines, rebalance_mix, spec, liquidity, shortfall, replenishment
    )
    books.buffers[TaxSegment.TAXABLE] = cash_buffer
    return advance_books(books, flow, returns).ptf5
