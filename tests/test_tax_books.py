# finproj - tax segments inside one portfolio year
# Copyright (C) 2025-2026 Alex Scherer
#
# Licensed under the GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later).
# Commercial licensing is also available; see LICENSE and COMMERCIAL-LICENSE.md.
#
# Run from project root with: python3 -m unittest tests.test_tax_books -v

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

from tax_books import TaxBooks, TaxSegment, TaxSpec, advance_books, plain_year


def close(left: float, right: float, tol: float = 1e-6) -> bool:
    return abs(left - right) <= max(tol, 1e-9 * max(abs(left), abs(right)))


CASH, BONDS, STOCKS = 0, 1, 2
MIX = [(BONDS, 50.0), (STOCKS, 50.0)]


def books(start: list[float], spec: TaxSpec) -> TaxBooks:
    opened = TaxBooks.open(start, MIX, spec, CASH, BONDS, BONDS)
    return opened


class TaxBookTests(unittest.TestCase):
    def test_fully_taxable_zero_rates_match_one_portfolio(self) -> None:
        start = [100.0, 450.0, 450.0]
        returns = [0.0, 0.02, 0.05]
        spec = TaxSpec(0.0, 0.0, [0.0, 0.0, 0.0], [(1, 0, 0), (1, 0, 0), (1, 0, 0)], [1, 1, 1])
        opened = books(start, spec)
        opened.buffers[0] = 100.0
        taxed = advance_books(opened, -40.0, returns).ptf5
        plain = plain_year(start, -40.0, returns, 100.0, MIX, CASH, BONDS, BONDS)
        self.assertTrue(all(close(left, right) for left, right in zip(taxed, plain)))
        self.assertTrue(close(taxed[CASH], 91.5))
        self.assertTrue(close(taxed[BONDS], 450.0))
        self.assertTrue(close(taxed[STOCKS], 450.0))

    def test_cash_withdrawal_realizes_no_gain(self) -> None:
        start = [40.0, 0.0, 60.0]
        spec = TaxSpec(0.0, 0.2, [0.0, 0.0, 0.0], [(1, 0, 0)] * 3, [1, 1, 0.0])
        opened = books(start, spec)
        snap = advance_books(opened, -40.0, [0.0, 0.0, 0.0])
        self.assertTrue(close(snap.withdrawals, 40.0))
        self.assertTrue(close(snap.rebalance_tax, 6.0), snap.rebalance_tax)
        self.assertTrue(close(snap.tax, 6.0))
        self.assertTrue(close(snap.ptf5[CASH], -6.0))
        self.assertTrue(close(snap.ptf5[BONDS], 30.0))
        self.assertTrue(close(snap.ptf5[STOCKS], 30.0))

    def test_rebalance_sale_realizes_the_gain_and_pays_from_cash(self) -> None:
        start = [100.0, 100.0, 100.0]
        spec = TaxSpec(0.0, 0.2, [0.0, 0.0, 0.0], [(1, 0, 0)] * 3, [1, 1, 0.5])
        opened = books(start, spec)
        opened.buffers[0] = 100.0
        snap = advance_books(opened, 0.0, [0.0, 0.0, 1.0])
        self.assertTrue(close(snap.rebalance_tax, 7.5), snap.rebalance_tax)
        self.assertTrue(close(snap.tax, 7.5))
        self.assertTrue(close(snap.ptf5[CASH], 92.5))
        self.assertTrue(close(snap.ptf5[BONDS], 150.0))
        self.assertTrue(close(snap.ptf5[STOCKS], 150.0))
        self.assertTrue(close(opened.basis[BONDS], 150.0))
        self.assertTrue(close(opened.basis[STOCKS], 37.5))

    def test_rebalance_loss_offsets_the_gain(self) -> None:
        start = [0.0, 100.0, 100.0]
        spec = TaxSpec(0.0, 0.2, [0.0, 0.0, 0.0], [(1, 0, 0)] * 3, [1, 2.0, 100.0 / 110.0])
        opened = books(start, spec)
        opened.buffers[0] = 40.0
        snap = advance_books(opened, 0.0, [0.0, 0.0, 0.1])
        self.assertTrue(close(snap.rebalance_tax, 0.0), snap.rebalance_tax)
        self.assertTrue(close(snap.ptf5[CASH], 10.0))

    def test_down_year_does_not_rebalance(self) -> None:
        start = [100.0, 100.0, 100.0]
        spec = TaxSpec(0.0, 0.2, [0.0, 0.0, 0.0], [(1, 0, 0)] * 3, [1, 1, 0.5])
        opened = books(start, spec)
        snap = advance_books(opened, 0.0, [0.0, -0.2, -0.1])
        self.assertTrue(close(snap.rebalance_tax, 0.0))
        self.assertTrue(close(snap.ptf5[BONDS], 80.0))
        self.assertTrue(close(snap.ptf5[STOCKS], 90.0))

    def test_deferred_rebalance_is_not_taxed(self) -> None:
        start = [0.0, 100.0, 100.0]
        shares = [(0, 1, 0)] * 3
        spec = TaxSpec(0.0, 0.2, [0.0, 0.0, 0.0], shares, [1, 1, 0.5])
        opened = books(start, spec)
        snap = advance_books(opened, 0.0, [0.0, 0.0, 1.0])
        self.assertTrue(close(snap.rebalance_tax, 0.0))
        self.assertTrue(close(snap.tax, 0.0))
        self.assertTrue(close(snap.ptf5[BONDS], 150.0))
        self.assertTrue(close(snap.ptf5[STOCKS], 150.0))

    def test_taxable_sale_grosses_up_the_gain(self) -> None:
        start = [0.0, 100.0, 0.0]
        spec = TaxSpec(0.0, 0.2, [0.0, 0.0, 0.0], [(1, 0, 0)] * 3, [1, 0.5, 1])
        opened = books(start, spec)
        snap = advance_books(opened, -90.0, [0.0, 0.0, 0.0])
        self.assertTrue(close(snap.withdrawals, 100.0, 1e-4), snap.withdrawals)
        self.assertTrue(close(snap.tax, 10.0, 1e-4), snap.tax)
        self.assertTrue(close(snap.gain_base, 50.0, 1e-4), snap.gain_base)
        self.assertTrue(close(snap.tax_basis, 0.0, 1e-4), snap.tax_basis)
        self.assertTrue(close(sum(snap.ptf5), 0.0, 1e-4), snap.ptf5)

    def test_deferred_withdrawal_is_ordinary_income(self) -> None:
        start = [0.0, 100.0, 0.0]
        shares = [(0, 1, 0), (0, 1, 0), (0, 1, 0)]
        spec = TaxSpec(0.25, 0.15, [0.0, 0.0, 0.0], shares, [1, 1, 1])
        opened = books(start, spec)
        snap = advance_books(opened, -75.0, [0.0, 0.0, 0.0])
        self.assertTrue(close(snap.withdrawals, 100.0))
        self.assertTrue(close(snap.tax, 25.0))
        self.assertTrue(close(snap.ordinary_tax, 25.0))
        self.assertTrue(close(snap.ordinary_base, 100.0))
        self.assertTrue(close(snap.gain_base, 0.0))
        self.assertTrue(close(snap.rebalance_tax, 0.0))
        self.assertTrue(close(sum(snap.ptf5), 0.0))

    def test_yield_tax_comes_off_the_taxable_asset(self) -> None:
        start = [0.0, 0.0, 100.0]
        spec = TaxSpec(0.25, 0.0, [0.0, 0.0, 0.02], [(1, 0, 0)] * 3, [1, 1, 1])
        opened = TaxBooks.open(start, [(STOCKS, 100.0)], spec, CASH, BONDS, BONDS)
        snap = advance_books(opened, 0.0, [0.0, 0.0, 0.0])
        self.assertTrue(close(snap.yield_tax, 0.5))
        self.assertTrue(close(snap.yield_base, 2.0))
        self.assertTrue(close(snap.yield_amount[STOCKS], 100.0))
        self.assertTrue(close(snap.yield_income[STOCKS], 2.0))
        self.assertTrue(close(snap.yield_income[CASH], 0.0))
        self.assertTrue(close(snap.ptf5[STOCKS], 99.5))
        self.assertTrue(close(opened.basis[STOCKS], 102.0))
        self.assertTrue(close(snap.tax_basis, 102.0))

    def test_taxable_keeps_enough_to_pay_yield_tax(self) -> None:
        shares = [(0.05, 0.95, 0.0)] * 3
        spec = TaxSpec(0.20, 0.20, [0.0, 0.0, 0.02], shares, [1.0, 1.0, 1.0])
        opened = TaxBooks.open([0.0, 0.0, 1000.0], [(STOCKS, 100.0)], spec, CASH, BONDS, BONDS)
        snap = advance_books(opened, -70.0, [0.0, 0.0, 0.0])
        taxable = snap.segment_value[TaxSegment.TAXABLE]
        self.assertGreaterEqual(taxable, 0.01)
        self.assertLess(taxable, 0.02)
        self.assertTrue(close(snap.yield_tax, 0.20), snap.yield_tax)
        self.assertGreater(snap.ordinary_tax, 0.0)
        self.assertGreater(snap.segment_value[TaxSegment.TAX_DEFERRED], 0.0)

    def test_taxable_keeps_enough_to_pay_gains_tax(self) -> None:
        shares = [(0.5, 0.5, 0.0)] * 3
        spec = TaxSpec(0.0, 0.20, [0.0, 0.0, 0.0], shares, [1.0, 1.0, 0.0])
        opened = TaxBooks.open([0.0, 0.0, 200.0], MIX, spec, CASH, BONDS, BONDS)
        snap = advance_books(opened, -90.0, [0.0, 0.0, 0.0])
        taxable = snap.segment_value[TaxSegment.TAXABLE]
        self.assertGreaterEqual(taxable, 0.01)
        self.assertLess(taxable, 0.02)
        self.assertGreater(snap.rebalance_tax, 0.0)
        self.assertGreater(snap.segment_value[TaxSegment.TAX_DEFERRED], 0.0)

    def test_taxable_still_funds_spending_it_can_cover(self) -> None:
        shares = [(0.5, 0.5, 0.0)] * 3
        spec = TaxSpec(0.20, 0.20, [0.0, 0.0, 0.02], shares, [1.0, 1.0, 1.0])
        opened = TaxBooks.open([0.0, 0.0, 1000.0], [(STOCKS, 100.0)], spec, CASH, BONDS, BONDS)
        snap = advance_books(opened, -100.0, [0.0, 0.0, 0.0])
        self.assertTrue(close(snap.segment_value[TaxSegment.TAXABLE], 398.0), snap.segment_value)
        self.assertTrue(close(snap.ordinary_tax, 0.0))
        self.assertTrue(close(snap.yield_tax, 2.0))

    def test_segments_keep_their_own_mix(self) -> None:
        start = [0.0, 100.0, 100.0]
        shares = [(1, 0, 0), (0, 1, 0), (1, 0, 0)]
        spec = TaxSpec(0.0, 0.0, [0.0, 0.0, 0.0], shares, [1, 1, 1])
        opened = books(start, spec)
        snap = advance_books(opened, 0.0, [0.0, 0.10, 0.0])
        self.assertTrue(close(opened.lines[0][STOCKS], 100.0))
        self.assertTrue(close(opened.lines[1][BONDS], 110.0))
        self.assertTrue(close(snap.segment_value[TaxSegment.TAXABLE], 100.0))
        self.assertTrue(close(snap.segment_value[TaxSegment.TAX_DEFERRED], 110.0))
        self.assertTrue(close(snap.segment_value[TaxSegment.TAX_FREE], 0.0))
        self.assertTrue(close(snap.ptf5[BONDS], 110.0))
        self.assertTrue(close(snap.ptf5[STOCKS], 100.0))


if __name__ == "__main__":
    unittest.main()
