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

import math
import random
import re
import sys
from abc import ABC, abstractmethod
from enum import Enum

from tax_books import TaxBooks, TaxSegment, advance_books

# Independent RNG streams mixed into the master seed (not PYTHONHASHSEED).
STREAM_RETURNS = 1
STREAM_VIVA = 2
STREAM_INFLATION = 3


def mix_seed(master: int, stream: int, projection_id: int) -> int:
    """Deterministic 64-bit seed from master + stream + projection id."""
    x = (int(master) + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    x ^= (int(stream) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x ^= (int(projection_id) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9 & 0xFFFFFFFFFFFFFFFF
    x = (x ^ (x >> 27)) * 0x94D049BB133111EB & 0xFFFFFFFFFFFFFFFF
    return (x ^ (x >> 31)) & 0xFFFFFFFFFFFFFFFF


class rc(Enum):
    """Risk class"""

    INFLATION = "inflation"
    MONEY_MARKET = "liquidity(liquidités[fr])"
    BOND = "bond(obligataire[fr])"
    EQUITY = "equity(actions[fr])"
    CRYPTO = "crypto currencies(crypto monnaies[fr])"
    PMETAL = "precious metal(métaux précieux[fr])"
    REAL_ESTATE = "real_estate(immobilier[fr])"

    @staticmethod
    def getDescription_o(risk_class, langage="en"):
        """return a description of risk_class"""

        def build_translation():

            nst = risk_class.value
            trs = {}

            # init translations

            p1 = re.compile(r"(.*)\((.*)\)")
            m1 = p1.match(nst)

            if m1:
                default_name, translations = m1.groups()
                trs[""] = default_name

                p2 = re.compile(r"(.*)\[(.*)\]")
                for translation_info in translations.split(","):
                    m2 = p2.match(translation_info)
                    if m2:
                        translation, language = m2.groups()
                        trs[language] = translation

            else:
                trs[""] = nst

            rc.risk_names[risk_class] = trs  # type: ignore[attr-defined]

        if risk_class not in rc.risk_names:  # type: ignore[attr-defined]
            build_translation()

        trs = rc.risk_names[risk_class]  # type: ignore[attr-defined]

        result = trs[langage] if langage in trs else trs[""]

        return result

    def getDescription(self, language="en"):

        return rc.getDescription_o(self, language)


rc.risk_names = {}  # type: ignore[attr-defined]


""" 

Helper functions

"""


def cv(value_str):
    """
    Converts a string to a float, handling thousand comma separators
    and 'k', 'm', 'b' suffixes for thousands, millions, and billions.
    Also handles percentage strings.

    Args:
        value_str (str): The input string to convert.

    Returns:
        float: The converted float value.

    Raises:
        ValueError: If the string cannot be converted to a float.
    """

    if isinstance(value_str, (int, float)):
        return float(value_str)
    elif not isinstance(value_str, str):
        raise TypeError("Input must be a string.")

    s = value_str.replace(",", "").strip().lower()

    multiplier = 1.0

    if s.endswith("%"):
        s = s[:-1]
        try:
            return float(s) / 100
        except ValueError:
            raise ValueError(f"Could not convert '{value_str}' to a float.")

    if s.endswith("k"):
        multiplier = 1e3
        s = s[:-1]
    elif s.endswith("m"):
        multiplier = 1e6
        s = s[:-1]
    elif s.endswith("b"):
        multiplier = 1e9
        s = s[:-1]

    try:
        return float(s) * multiplier
    except ValueError:
        raise ValueError(f"Could not convert '{value_str}' to a float.")


def header(text, pattern="-", width=80):
    text = f" {text} "
    left = (width - len(text)) // 2
    right = width - left - len(text)
    return pattern * left + text + pattern * right


"""
Random variables
"""


class RV(ABC):
    @abstractmethod
    def draw(self) -> float:
        pass


class Norm(RV):
    """Normal distribition"""

    def __init__(self, mu=0.0, sigma=1.0):
        self.mu = mu
        self.sigma = sigma

        self.rn = random.Random()

    def draw(self):
        # Gauss is always consumed. Returning early would shift every later draw.
        value = self.rn.gauss(mu=self.mu, sigma=self.sigma)
        if self.sigma == 0.0:
            return self.mu
        return value


def build_correlation_matrix(risk_classes, correlations=None):
    """
    Build a symmetric correlation matrix for the given risk classes.

    :param risk_classes: ordered list of rc values
    :param correlations: optional dict mapping (rc_a, rc_b) pairs to correlation coefficients
    """
    n = len(risk_classes)
    matrix = [[0.0] * n for _ in range(n)]
    for i in range(n):
        matrix[i][i] = 1.0

    if not correlations:
        return matrix

    index = {risk_class: i for i, risk_class in enumerate(risk_classes)}
    for (risk_a, risk_b), rho in correlations.items():
        if risk_a not in index or risk_b not in index:
            raise ValueError(f"Unknown risk class in correlation: {risk_a}, {risk_b}")
        i, j = index[risk_a], index[risk_b]
        matrix[i][j] = rho
        matrix[j][i] = rho

    return matrix


def cholesky_decomposition(matrix):
    """Return lower-triangular Cholesky factor L such that matrix = L @ L.T"""
    n = len(matrix)
    L = [[0.0] * n for _ in range(n)]

    for i in range(n):
        for j in range(i + 1):
            s = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                val = matrix[i][i] - s
                if val <= 0:
                    raise ValueError(
                        f"Correlation matrix is not positive definite (failed at diagonal index {i})"
                    )
                L[i][j] = math.sqrt(val)
            else:
                L[i][j] = (matrix[i][j] - s) / L[j][j]

    return L


class CorrelatedReturns:
    """
    Draw correlated annual returns for all risk classes using a Cholesky decomposition
    of the correlation matrix and independent standard normal shocks.
    """

    def __init__(self, risk_distrib, correlations=None, risk_classes=None, rng=None):
        self.risk_distrib = risk_distrib
        self.risk_classes = list(risk_classes or risk_distrib.keys())
        self.rng = rng if rng is not None else random.Random()

        corr_matrix = build_correlation_matrix(self.risk_classes, correlations)
        self.cholesky = cholesky_decomposition(corr_matrix)
        self._joint = None
        self._infl_rng = None

    def seed(self, seed: int) -> None:
        self.rng.seed(int(seed))

    def use_joint(self, joint, inflation_seed: int) -> None:
        """Correlate returns with an inflation shock drawn on its own stream."""
        self._joint = joint
        self._infl_rng = random.Random(int(inflation_seed))

    def clear_joint(self) -> None:
        self._joint = None
        self._infl_rng = None

    def draw(self, period):
        """
        Draw one correlated return sample per risk class for the given period.

        Returns a dict keyed by rc with return values expressed in percent (same units as Norm.draw()).
        """
        n = len(self.risk_classes)
        z = [self.rng.gauss(0, 1) for _ in range(n)]
        if self._joint is not None and self._infl_rng is not None:
            z = [self._infl_rng.gauss(0, 1), *z]
            factor_row = 1
            factor = self._joint
        else:
            factor_row = 0
            factor = self.cholesky
        returns = {}

        for i, risk_class in enumerate(self.risk_classes):
            rv = self.risk_distrib[risk_class].distribution[period]
            row = i + factor_row
            correlated_z = sum(factor[row][j] * z[j] for j in range(len(z)))
            # Zero volatility is exactly mu. The shock above is still drawn so
            # the other assets keep this random stream, and 0 * non-finite is avoided.
            if rv.sigma == 0.0:
                returns[risk_class] = rv.mu
            else:
                returns[risk_class] = rv.mu + rv.sigma * correlated_z

        return returns


"""
Risks
"""


class Risk:
    """A risk class"""

    def __init__(self, asset_id, name, quantifications, max_year):
        self.asset_id = asset_id
        self.name = name

        # init distribution
        self.distribution = init_distrib(quantifications, max_year=max_year)

    @staticmethod
    def buildRisks(risk_param, max_year, asset_names=None):
        """
        Static method to create a set of risks

        :param risk_param: assumptions for risk distribution keyed by asset id
        :param max_year: the number of years to project
        :param asset_names: optional asset id -> display name mapping
        """
        result = {}
        for asset_id in risk_param:
            display_name = (
                asset_names.get(asset_id, asset_id) if asset_names else asset_id
            )
            result[asset_id] = Risk(
                asset_id=asset_id,
                name=display_name,
                quantifications=risk_param[asset_id],
                max_year=max_year,
            )
        return result


def init_distrib(distrib_info_list, max_year):
    result = {}
    y2 = max_year + 1
    for distrib_info in distrib_info_list[::-1]:
        rvn = distrib_info["rv"]
        if rvn == "norm":
            rv = Norm(mu=distrib_info["mu"], sigma=distrib_info["sigma"])
        else:
            raise ValueError(f"Unknown random variable class '{rvn}'")
        y1 = distrib_info["from_year"]
        items = {y: rv for y in range(y1, y2)}
        y2 = y1
        result.update(items)

    return result


class Portfolio:
    def __init__(self, lines):
        self.lines = lines

    @staticmethod
    def create(amount, composition):
        lines = {key: value * amount for key, value in composition.items()}
        return Portfolio(lines)

    @staticmethod
    def create_liquidity_buffer(amount, liquidity_asset_id):
        return Portfolio.create(amount=amount, composition={liquidity_asset_id: 1.0})

    @staticmethod
    def create_non_cash(amount, risk_mix):
        """
        Docstring for create_non_cash

        :param capital: portfolio amount
        :param risk_mix: Description
        """

        # get the key of the first risk
        k = next(iter(risk_mix.keys()))

        # create non cash with all capital on the first risk
        p = Portfolio.create(amount=amount, composition={k: 1})

        # rebalance across all rosks
        p.rebalance(targetMix=risk_mix)

        return p

    def dup(self):
        return Portfolio(self.lines.copy())

    def __add__(self, otherPortfolio):
        """
        operator + overriden to allow the addition of two portfolios.

        :param self: Description
        :param otherPortfolio: Description
        """
        lines1, lines2 = self.lines, otherPortfolio.lines
        keys1 = list(lines1.keys())
        keys2 = list(lines2.keys())
        keys = set(keys1 + keys2)
        s = {}
        for key in keys:
            t = lines1.get(key, 0.0)
            if key in lines2:
                t += lines2[key]
            s[key] = t

        return Portfolio.create(amount=1.0, composition=s)

    def applyReturns(self, returns=None):
        if returns is None:
            returns = {}
        for risk_class in returns:
            if risk_class in self.lines:
                # A sleeve cannot fall through zero: 1+r is floored at 0.
                self.lines[risk_class] *= max(0.0, 1 + returns[risk_class])

    def growByPeriodMovement(self, movements=None):
        if movements is None:
            movements = {}
        for risk_class in movements:
            if risk_class in self.lines:
                self.lines[risk_class] += movements[risk_class]

    def rebalance(self, targetMix=None):
        if targetMix is None:
            targetMix = {}
        total_weight = sum(targetMix.values())
        if not targetMix or total_weight == 0:
            return
        v = self.value(targetMix.keys())
        for risk_class in targetMix:
            self.lines[risk_class] = v * targetMix[risk_class] / total_weight

    def value(self, lines=None):
        if lines is None:
            lines = {}
        v = 0.0
        for line in lines:
            if line in self.lines:
                v += self.lines[line]
        return v

    def total_value(self):
        lines = self.lines.keys()
        return self.value(lines)

    def getComposition(self):
        tv = self.total_value()
        result = {}
        for risk_class in self.lines:
            rcv = self.lines[risk_class]
            share = 0.0 if tv == 0.0 else rcv / tv
            result[risk_class] = (f"{rcv:,.0f}", f"{share:,.1%}")
        return result

    def getCompoStr(self, asset_names=None):
        result = ""
        fs = r"{:<15} {:>20} ({:>6})"
        for k, v in self.getComposition().items():
            label = asset_names.get(k, k) if asset_names else k
            result += f"{fs.format(label, v[0], v[1])}\n"
        result += "-" * len(fs.format("", "", "100.0%")) + "\n"
        result += fs.format("total NAV", f"{self.total_value():,.0f}", "100.0%") + "\n"
        return result


class Observer(ABC):
    """An abstract class that observe things when its process method is invoked"""

    @abstractmethod
    def processNotification(self, observed, **params):
        """Method that get info and do something with it"""


class Observable:
    def __init__(self):
        self.observers = []

    def registerObserver(self, observer: Observer):
        self.observers.append(observer)

    def notifyObservers(self, **params):
        for observer in self.observers:
            observer.processNotification(self, **params)


class ps(Enum):
    START = "Beginning of Simulation"
    BOP = "Beginning of Period"
    EOP = "End of Period"
    WRAPUP = "End of Simulation"


class Projection(Observable):
    """
    A class that projects a P&L over multiple years using specified assumptions
    """

    def __init__(
        self,
        initial_capital,
        flows: list[float],
        cashBuffer,
        risk_mix,
        risk_distrib,
        nb_years,
        nb_projections,
        asset_catalog,
        correlations=None,
        rng_seed: int = 1,
        tax=None,
    ):
        """
        arguments:
            initial_capital:        the initial amount of capital
            flows:            the flows of money in and out of the portfolio
            cashBuffer:     the target amount of cash that needs to be held when possible
            risk_mix:       the allocation of capital by asset id
            risk_distrib:   the risk distributions keyed by asset id
            nb_years:       the number of years to run
            nb_projections: the number of projections to run
            asset_catalog:  asset definitions and role mapping
            correlations:   optional dict of (asset_id, asset_id) pairs to correlation coefficients
            rng_seed:       master seed; each projection reseeds returns from this
        """

        super().__init__()
        self.rng_seed = int(rng_seed)
        self.asset_catalog = asset_catalog
        self.liquidity_asset_id = asset_catalog.liquidity_id()
        self.shortfall_asset_id = asset_catalog.shortfall_id()
        self.replenishment_asset_id = asset_catalog.replenishment_id()
        self.initial_capital = cv(initial_capital)
        self.nb_years = nb_years
        if len(flows) != nb_years:
            self.set_flows([0.0] * nb_years)
        else:
            self.set_flows(flows)
        self.cashBuffer = cv(cashBuffer)
        self.risk_mix = risk_mix
        self.rebalance_mix = {
            asset_id: weight
            for asset_id, weight in risk_mix.items()
            if asset_catalog.get(asset_id).rebalance
        }
        self.risk_distribution = risk_distrib
        self.correlated_returns = CorrelatedReturns(
            risk_distrib, correlations=correlations
        )
        self.nb_projections = nb_projections
        self.wealth_rates: list[float] = [0.0] * nb_years
        self.tax_input = tax
        self.tax_books = None
        self._tax_ids: list[str] = []

    def set_flows(self, flows: list[float]):
        if len(flows) != self.nb_years:
            raise ValueError(
                f"Number of flows ({len(flows)}) does not match number of years ({self.nb_years})"
            )
        self.flows = flows

    def set_wealth_rates(self, rates: list[float]):
        if len(rates) != self.nb_years:
            raise ValueError(
                f"Number of wealth rates ({len(rates)}) does not match number of years ({self.nb_years})"
            )
        self.wealth_rates = rates

    def run(self, id):
        """
        Method to run a single projection
        id: the id of the projection to run
        """

        # init simulation
        self.start(id)

        # run all periods
        for period in range(1, self.nb_years + 1):
            self.processPeriod(period)

        # wrap up
        self.wrapUp()

    def start(self, id):

        # init id
        self.id = id
        self.correlated_returns.seed(mix_seed(self.rng_seed, STREAM_RETURNS, id))

        # initiate period
        self.period = 0

        # create a portfolio made 100% of the liquidity buffer asset
        cashAmount = self.cashBuffer
        cash_ptf = Portfolio.create_liquidity_buffer(
            cashAmount, self.liquidity_asset_id
        )

        # create non cash portfolio
        nonCashAmount = self.initial_capital - cashAmount
        nonCash_ptf = Portfolio.create_non_cash(
            amount=nonCashAmount, risk_mix=self.risk_mix
        )

        # define portfolio as cash + non cash portfolios
        self.ptf_eop = cash_ptf + nonCash_ptf
        self.tax_books = None
        if self.tax_input is not None and self.tax_input.active():
            self._open_tax_books()

        # notify observers
        self.notifyObservers(step=ps.START)

    def _open_tax_books(self) -> None:
        ids = list(self.asset_catalog.ids)
        index = {asset_id: position for position, asset_id in enumerate(ids)}
        start = [float(self.ptf_eop.lines.get(asset_id, 0.0)) for asset_id in ids]
        mix = [
            (index[asset_id], float(weight))
            for asset_id, weight in self.rebalance_mix.items()
            if asset_id in index
        ]
        self._tax_ids = ids
        self.tax_books = TaxBooks.open(
            start,
            mix,
            self.tax_input.for_ids(ids),
            index[self.liquidity_asset_id],
            index[self.shortfall_asset_id],
            index[self.replenishment_asset_id],
        )

    def _portfolio_from(self, values: list[float]):
        return Portfolio(
            {asset_id: values[position] for position, asset_id in enumerate(self._tax_ids)}
        )

    def _period_flow(self, period: int) -> float:
        """Fixed cash flow plus this year's wealth-linked fraction of opening value."""
        opening = self.ptf_eop.total_value()
        rate = self.wealth_rates[period - 1] if self.wealth_rates else 0.0
        wealth_dollars = 0.0 if opening <= 0.0 else opening * rate
        return self.flows[period - 1] + wealth_dollars

    def _draw_returns(self, period: int) -> dict[str, float]:
        """Decimal returns for the year, floored at -100% so they match applyReturns."""
        return {
        key: max(-1.0, value / 100.0)
            for key, value in self.correlated_returns.draw(period).items()
        }

    def _process_tax_period(self, period: int) -> None:
        self.period = period
        flow = self._period_flow(period)
        self.notifyObservers(step=ps.BOP)
        self.returns = self._draw_returns(period)
        ordered = [self.returns.get(asset_id, 0.0) for asset_id in self._tax_ids]
        snap = advance_books(self.tax_books, flow, ordered)
        self.ptf_bop = self._portfolio_from(snap.bop)
        self.ptf1 = self._portfolio_from(snap.ptf1)
        self.ptf2 = self._portfolio_from(snap.ptf2)
        self.ptf3 = self._portfolio_from(snap.ptf3)
        self.ptf4 = self._portfolio_from(snap.ptf4)
        self.ptf5 = self._portfolio_from(snap.ptf5)
        self.ptf_eop = self.ptf5
        self.contributions = snap.contributions
        self.withdrawals = snap.withdrawals
        self.availableCash = snap.available_after
        self.cashDepletion = snap.cash_depletion
        self.shortfall = snap.shortfall
        self.cashReplenishment = snap.cash_replenishment
        self.financialGainLoss = snap.gain
        self.taxPaid = snap.tax
        self.yieldTax = snap.yield_tax
        self.rebalanceTax = snap.rebalance_tax
        self.incomeTax = snap.ordinary_tax
        self.yieldBase = snap.yield_base
        self.incomeBase = snap.ordinary_base
        self.gainBase = snap.gain_base
        self.taxBasis = snap.tax_basis
        self.taxableValue = snap.segment_value[TaxSegment.TAXABLE]
        self.deferredValue = snap.segment_value[TaxSegment.TAX_DEFERRED]
        self.freeValue = snap.segment_value[TaxSegment.TAX_FREE]
        self.yieldAmount = {}
        self.yieldIncome = {}
        for asset_id, amount, income in zip(self._tax_ids, snap.yield_amount, snap.yield_income):
            if income > 1e-9:
                self.yieldAmount[asset_id] = amount
                self.yieldIncome[asset_id] = income
        self.notifyObservers(step=ps.EOP)

    def processPeriod(self, period):
        if self.tax_books is not None:
            self._process_tax_period(period)
            return

        # retrieve period
        self.period = period
        flow = self._period_flow(period)
        self.contributions = max(flow, 0)
        self.withdrawals = max(-flow, 0)
        contributions = self.contributions
        withdrawals = self.withdrawals

        # notify observers
        self.notifyObservers(step=ps.BOP)

        # retrieve parameters
        self.ptf_bop = self.ptf_eop.dup()

        # determine how much cash is available
        self.ptf_bop.lines[self.liquidity_asset_id] += contributions
        self.availableCash = self.ptf_bop.lines[self.liquidity_asset_id]
        self.cashDepletion = min(withdrawals, self.availableCash)
        self.availableCash -= self.cashDepletion

        # reflect cash depletion

        self.ptf1 = self.ptf_bop.dup()
        self.shortfall = withdrawals - self.cashDepletion
        self.ptf1.lines[self.liquidity_asset_id] -= self.cashDepletion
        if self.shortfall_asset_id not in self.ptf1.lines:
            self.ptf1.lines[self.shortfall_asset_id] = 0.0
        self.ptf1.lines[self.shortfall_asset_id] -= self.shortfall

        # rebalance portfolio (holdings with rebalance off keep their balance)
        self.ptf2 = self.ptf1.dup()
        self.ptf2.rebalance(self.rebalance_mix)
        v1 = self.ptf2.total_value()

        # investment income (correlated draws via Cholesky decomposition)
        self.returns = self._draw_returns(period)

        # Apply returns
        self.ptf3 = self.ptf2.dup()
        self.ptf3.applyReturns(self.returns)
        v2 = self.ptf3.total_value()

        # Financial Gain Loss
        self.financialGainLoss = v2 - v1

        # determine if replenishment of cash is needed
        if self.financialGainLoss >= 0:
            liquidity_balance = self.ptf3.lines.get(self.liquidity_asset_id, 0.0)
            self.cashReplenishment = min(self.cashBuffer - liquidity_balance, v2 - v1)
            self.ptf4 = self.ptf3.dup()
            if self.replenishment_asset_id not in self.ptf4.lines:
                self.ptf4.lines[self.replenishment_asset_id] = 0.0
            if self.liquidity_asset_id not in self.ptf4.lines:
                self.ptf4.lines[self.liquidity_asset_id] = 0.0
            self.ptf4.growByPeriodMovement(
                {
                    self.liquidity_asset_id: +self.cashReplenishment,
                    self.replenishment_asset_id: -self.cashReplenishment,
                }
            )
            self.ptf5 = self.ptf4.dup()
            self.ptf5.rebalance(self.rebalance_mix)
        else:
            self.cashReplenishment = 0
            self.ptf5 = self.ptf4 = self.ptf3

        self.ptf_eop = self.ptf5

        self.notifyObservers(step=ps.EOP)

    def wrapUp(self):
        """this method to run at the end"""

        self.notifyObservers(step=ps.WRAPUP)


class StatisticalObserver(Observer):
    """
    Class to observe quantity in a projection and store value to enable statistic analysis
    """

    def __init__(self, quantity=lambda: None, condition=lambda: True):
        self.quantity = quantity
        self.condition = condition
        self.values = []
        self._reset_moment_data()

    def _reset_moment_data(self):
        """Reset moment data"""
        self._mdata = {}

    def processNotification(self, observed, **params):
        """Method to respond to notification"""

        # test if process should apply
        if self.condition(observed, **params):
            # reset data used for calculations of all moment
            self._reset_moment_data()
            v = self.quantity(observed, **params)
            if v is None:
                raise ValueError("Value not defined")
            self.values.append(v)

    def mean(self):
        if "mean" not in self._mdata:
            values = self.values
            length = len(values)
            self._mdata["mean"] = sum(values) / length if length > 0 else float("nan")
        return self._mdata["mean"]

    def std(self):
        if "std" not in self._mdata:
            values = self.values
            if len(values) == 0:
                self._mdata["std"] = float("nan")
            else:
                m = self.mean()
                v = sum([v * v for v in values]) / len(values) - m * m
                self._mdata["std"] = math.sqrt(v)
        return self._mdata["std"]

    def quantile(self, pct):
        """0<pct<=1"""

        if "ord" not in self._mdata:
            self._mdata["ord"] = sorted(self.values)
        length = len(self.values)
        i = round(length * pct * length / (length + 1))
        return self._mdata["ord"][i]

    def min(self):
        return self.quantile(0.0)

    def max(self):
        return self.quantile(1.0)

    def __repr__(self):
        details = self.getDetails()
        simplified = " - ".join(details[1:-1].split("|")[0:3])
        return f"[{simplified}]"

    def getDetails(self):
        m, s, N, min_, max_ = (
            self.mean(),
            self.std(),
            len(self.values),
            self.min(),
            self.max(),
        )
        s = f"[mean = {m:,.0f} | std = {s:,.0f} | N={N:,.0f} | min={min_:,.0f} | max={max_:,.0f}"
        for pct in [0.01, 0.1, 0.5]:
            s += f" | q({pct * 100}%)={self.quantile(pct):,.2f}"
        s += "]"
        return s


class NavFanObserver(Observer):
    """Collect NAV at end-of-period for each year across all simulation projections."""

    def __init__(self, max_year: int):
        self.max_year = max_year
        self.values_by_year: dict[int, list[float]] = {
            year: [] for year in range(1, max_year + 1)
        }

    def processNotification(self, observed, **params):
        step = params.get("step")
        period = observed.period
        if step != ps.EOP or period < 1 or period > self.max_year:
            return
        nav = observed.ptf_eop.total_value()
        self.values_by_year[period].append(nav)

    def years(self) -> list[int]:
        return list(range(1, self.max_year + 1))

    @staticmethod
    def _quantile(values: list[float], pct: float) -> float:
        if not values:
            return float("nan")
        ordered = sorted(values)
        length = len(values)
        index = round(length * pct * length / (length + 1))
        return ordered[index]

    def mean_curve(self) -> list[float]:
        return [
            sum(self.values_by_year[year]) / len(self.values_by_year[year])
            if self.values_by_year[year]
            else float("nan")
            for year in self.years()
        ]

    def std_curve(self) -> list[float]:
        stds = []
        for year in self.years():
            values = self.values_by_year[year]
            if len(values) < 2:
                stds.append(0.0 if values else float("nan"))
                continue
            mean = sum(values) / len(values)
            variance = sum(v * v for v in values) / len(values) - mean * mean
            stds.append(math.sqrt(max(variance, 0.0)))
        return stds

    def quantile_curve(self, pct: float) -> list[float]:
        return [self._quantile(self.values_by_year[year], pct) for year in self.years()]

    def latest_projection_curve(self) -> list[float]:
        """End-of-year NAV for the most recently completed simulation projection."""
        return [
            self.values_by_year[year][-1] if self.values_by_year[year] else float("nan")
            for year in self.years()
        ]


class AuditObserver(Observer):
    def __init__(self, out=sys.stdout):
        super().__init__()
        self.out = out

    def processNotification(self, observed, **params):
        step = params["step"]
        id = observed.id
        period = observed.period
        out = self.out

        if step == ps.START:
            print(
                header(f"Period 0 ( simulation {id:0>5})", pattern="#") + "\n", file=out
            )
            print(
                observed.ptf_eop.getCompoStr(observed.asset_catalog.name_map()),
                file=out,
            )
            print(file=out)

        elif step == ps.BOP:
            print(header(f"Period {period: >2}", pattern="*") + "\n", file=out)
        elif step == ps.EOP:
            print(
                observed.ptf_eop.getCompoStr(observed.asset_catalog.name_map()),
                file=out,
            )
        elif step == ps.WRAPUP:
            print("\n" * 2, file=out)
        else:
            raise ValueError(f"No code for step {step}")


class CSV_Observer(Observer):
    def __init__(self, file_name):
        super().__init__()
        self.file_name = file_name
        self.lines = []
        self.ptfs = ["ptf_bop", "ptf_eop", "ptf1", "ptf2", "ptf3", "ptf4", "ptf5"]
        self.vars = [
            "contributions",
            "withdrawals",
            "availableCash",
            "cashBuffer",
            "cashDepletion",
            "shortfall",
            "cashReplenishment",
            "financialGainLoss",
        ]

    def _addLine(self, items):
        line = ",".join(items)
        self.lines.append(line)

    def addHeader(self, observed):
        if observed.id == 1:
            self._addLine(["simulation", "period", "variable", "risk", "value"])

    def write_data(self, observed):

        def newLine(variable, risk, value):
            self._addLine(
                [f"{observed.id}", f"{observed.period}", variable, risk, f"{value}"]
            )

        asset_names = observed.asset_catalog.name_map()

        # write portfolios
        for item in self.ptfs:
            lines = observed.__dict__[item].lines
            for line in lines:
                value = lines[line]
                newLine(item, asset_names.get(line, line), value)

        # write returns
        for line in observed.returns:
            value = observed.returns[line]
            newLine("returns", asset_names.get(line, line), value)

        # write withdrawals and other quantities
        for var in self.vars:
            newLine(var, "", observed.__dict__[var])
        if "taxPaid" in observed.__dict__:
            newLine("tax", "", observed.taxPaid)
            newLine("yieldTax", "", observed.yieldTax)
            newLine("rebalanceTax", "", observed.rebalanceTax)
            newLine("incomeTax", "", observed.incomeTax)
            newLine("yieldBase", "", observed.yieldBase)
            newLine("incomeBase", "", observed.incomeBase)
            newLine("gainBase", "", observed.gainBase)
            newLine("taxBasis", "", observed.taxBasis)
            newLine("taxableValue", "", observed.taxableValue)
            newLine("deferredValue", "", observed.deferredValue)
            newLine("freeValue", "", observed.freeValue)
            for asset_id, income in getattr(observed, "yieldIncome", {}).items():
                label = asset_names.get(asset_id, asset_id)
                newLine("yieldAmount", label, observed.yieldAmount.get(asset_id, 0.0))
                newLine("yieldIncome", label, income)

    def save(self, observed):

        # check if current projection is the last
        if observed.id == observed.nb_projections:
            with open(self.file_name, "w") as f:
                for line in self.lines:
                    print(line, file=f)

    def processNotification(self, observed, **params):
        step = params["step"]

        indirection = {
            ps.START: self.addHeader,
            ps.EOP: self.write_data,
            ps.WRAPUP: self.save,
        }

        if step in indirection:
            indirection[step](observed)


if __name__ == "__main__":
    raise RuntimeError(
        "This code is meant to be used as a library, not to be run. "
        "Run code/inv_proj_run.py instead."
    )
