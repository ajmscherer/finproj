"""Three tax segments inside one portfolio year.

Rebalancing stays inside a segment. Rates of zero and a fully taxable book
follow the same year as one portfolio.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def _total(lines: list[float]) -> float:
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


def _rate(value: float) -> float:
    if value <= 0:
        return 0.0
    if value >= 0.99:
        return 0.99
    return value


@dataclass
class TaxSpec:
    """Rates and yields are fractions of 1. Shares are taxable, deferred, tax-free."""

    ordinary: float
    gains: float
    yields: list[float]
    shares: list[tuple[float, float, float]]
    basis_ratio: list[float]

    def active(self) -> bool:
        if self.ordinary > 0 or self.gains > 0:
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


@dataclass
class TaxBooks:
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
        width = len(start)
        lines = [[0.0] * width for _ in range(3)]
        basis = [0.0] * width
        for index, value in enumerate(start):
            taxable, deferred, free = _shares(spec, index)
            lines[0][index] = value * taxable
            lines[1][index] = value * deferred
            lines[2][index] = value * free
            ratio = spec.basis_ratio[index] if index < len(spec.basis_ratio) else 1.0
            basis[index] = lines[0][index] * ratio
        targets = [_target(rebalance_mix, spec, segment) for segment in range(3)]
        buffers = [segment[liquidity] if liquidity < width else 0.0 for segment in lines]
        return cls(lines, basis, targets, buffers, liquidity, shortfall, replenishment, spec)


def _shares(spec: TaxSpec, index: int) -> tuple[float, float, float]:
    if index >= len(spec.shares):
        return 1.0, 0.0, 0.0
    taxable, deferred, free = spec.shares[index]
    total = taxable + deferred + free
    if total <= 0:
        return 1.0, 0.0, 0.0
    return taxable / total, deferred / total, free / total


def _target(mix: list[tuple[int, float]], spec: TaxSpec, segment: int) -> list[tuple[int, float]]:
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


def _sale_tax(before: list[float], after: list[float], basis: list[float], gains: float) -> tuple[float, list[float]]:
    tax = 0.0
    updated = list(basis)
    for index, start in enumerate(before):
        sold = start - after[index]
        if sold <= 1e-12 or start <= 1e-12:
            continue
        fraction = min(1.0, sold / start)
        gain = fraction * (start - basis[index])
        if gain > 0:
            tax += gains * gain
        updated[index] = basis[index] * (1.0 - fraction)
    return tax, updated


def _transfer_basis(before: list[float], after: list[float], basis: list[float]) -> list[float]:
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
) -> tuple[list[float], list[float], float]:
    updated = list(lines)
    updated_basis = list(basis)
    tax = 0.0
    for index, yield_rate in enumerate(yields):
        if index >= len(updated) or yield_rate <= 0 or updated[index] <= 0:
            continue
        income = updated[index] * yield_rate
        paid = min(updated[index], ordinary * income)
        updated[index] -= paid
        updated_basis[index] += income
        tax += paid
    return updated, updated_basis, tax


def _net_of(books: TaxBooks, segment: int, gross: float) -> float:
    if gross <= 0:
        return 0.0
    if segment == 1:
        return gross * (1.0 - _rate(books.spec.ordinary))
    if segment == 2 or books.spec.gains <= 0:
        return gross
    _bop, held, _mixed, _contributions, _withdrawals, _depletion, _gap = _pre_return(
        books.lines[segment], -gross, books.liquidity, books.shortfall, []
    )
    tax, _basis = _sale_tax(books.lines[segment], held, books.basis, _rate(books.spec.gains))
    return gross - tax


def _gross_for(books: TaxBooks, segment: int, need: float, allow_negative: bool) -> float:
    if need <= 1e-8:
        return 0.0
    value = max(_total(books.lines[segment]), 0.0)
    if segment == 1 and books.spec.ordinary > 0:
        gross = need / (1.0 - _rate(books.spec.ordinary))
    elif segment == 0 and books.spec.gains > 0:
        low = need
        high = need / (1.0 - _rate(books.spec.gains))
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


def _route(books: TaxBooks, flow: float) -> list[float]:
    if flow >= 0:
        return [flow, 0.0, 0.0]
    need = -flow
    grosses = [0.0, 0.0, 0.0]
    active = [index for index, lines in enumerate(books.lines) if _total(lines) > 1e-8]
    if not active:
        active = [0]
    last = active[-1]
    for index in active:
        if need <= 1e-6:
            break
        gross = _gross_for(books, index, need, index == last)
        grosses[index] = gross
        need -= _net_of(books, index, gross)
    if need > 1e-4:
        grosses[0] += _gross_for(books, 0, need, True)
    return [-amount for amount in grosses]


def _add(into: list[float], lines: list[float]) -> None:
    for index, value in enumerate(lines):
        into[index] += value


def _blank(width: int) -> list[float]:
    return [0.0] * width


def advance_books(books: TaxBooks, flow: float, returns: list[float]) -> YearSnap:
    """One year. `returns` are decimal rates, already floored at -100%."""
    width = len(books.lines[0])
    flows = _route(books, flow)
    stages = {name: _blank(width) for name in ("bop", "ptf1", "ptf2", "ptf3", "ptf4", "ptf5")}
    contributions = 0.0
    withdrawals = 0.0
    depletion = 0.0
    gap = 0.0
    replenished = 0.0
    gain = 0.0
    sale_tax = 0.0
    yield_tax = 0.0

    for segment, segment_flow in enumerate(flows):
        lines = books.lines[segment]
        incoming = max(segment_flow, 0.0)
        outgoing = max(-segment_flow, 0.0)
        if incoming > 0 and segment == 0:
            books.basis[books.liquidity] += incoming
        bop, held, mixed, _contributions, _withdrawals, taken, short = _pre_return(
            lines, segment_flow, books.liquidity, books.shortfall, books.targets[segment]
        )
        contributions += incoming
        withdrawals += outgoing
        depletion += taken
        gap += short
        if segment == 0 and outgoing > 0:
            paid, books.basis = _sale_tax(bop, held, books.basis, _rate(books.spec.gains))
            sale_tax += paid
        elif segment == 1 and outgoing > 0:
            sale_tax += outgoing * _rate(books.spec.ordinary)
        if segment == 0:
            books.basis = _transfer_basis(held, mixed, books.basis)
        market = [_grow(value, returns[index] if index < len(returns) else 0.0) for index, value in enumerate(mixed)]
        market_gain = _total(market) - _total(mixed)
        gain += market_gain
        grown = market
        if segment == 0:
            grown, books.basis, paid = _apply_yield(grown, books.basis, books.spec.yields, _rate(books.spec.ordinary))
            yield_tax += paid
        if market_gain >= 0.0:
            refill = min(books.buffers[segment] - grown[books.liquidity], market_gain)
            moved = _clone(grown)
            moved[books.liquidity] += refill
            moved[books.replenishment] -= refill
            finished = _clone(moved)
            _rebalance(finished, books.targets[segment])
            if segment == 0:
                books.basis = _transfer_basis(grown, finished, books.basis)
            replenished += refill
        else:
            moved = grown
            finished = grown
        books.lines[segment] = finished
        _add(stages["bop"], bop)
        _add(stages["ptf1"], held)
        _add(stages["ptf2"], mixed)
        _add(stages["ptf3"], market)
        _add(stages["ptf4"], moved)
        _add(stages["ptf5"], finished)

    return YearSnap(
        bop=stages["bop"],
        ptf1=stages["ptf1"],
        ptf2=stages["ptf2"],
        ptf3=stages["ptf3"],
        ptf4=stages["ptf4"],
        ptf5=stages["ptf5"],
        contributions=contributions,
        withdrawals=withdrawals,
        cash_depletion=depletion,
        shortfall=gap,
        available_after=stages["bop"][books.liquidity] - depletion,
        cash_replenishment=replenished,
        gain=gain,
        tax=sale_tax + yield_tax,
        yield_tax=yield_tax,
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
    spec = TaxSpec(0.0, 0.0, [0.0] * len(lines), [(1.0, 0.0, 0.0)] * len(lines), [1.0] * len(lines))
    books = TaxBooks.open(lines, rebalance_mix, spec, liquidity, shortfall, replenishment)
    books.buffers[0] = cash_buffer
    return advance_books(books, flow, returns).ptf5
