//! Three tax segments inside one portfolio year.
//!
//! This matches `code/tax_books.py`. A spec without a tax block never enters here.

use super::{grow_sleeve, rebalance, total};

/// One tax sleeve. The discriminant is that sleeve's index in a book's lines.
#[repr(usize)]
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum TaxSegment {
    Taxable = 0,
    TaxDeferred = 1,
    TaxFree = 2,
}

impl TaxSegment {
    const ALL: [TaxSegment; 3] = [
        TaxSegment::Taxable,
        TaxSegment::TaxDeferred,
        TaxSegment::TaxFree,
    ];

    fn index(self) -> usize {
        self as usize
    }
}

/// One portfolio checkpoint inside the year, in order.
#[repr(usize)]
#[derive(Clone, Copy, PartialEq, Eq)]
enum YearStage {
    Bop = 0,
    Held = 1,
    Mixed = 2,
    Market = 3,
    Moved = 4,
    Finished = 5,
}

impl YearStage {
    const ALL: [YearStage; 6] = [
        YearStage::Bop,
        YearStage::Held,
        YearStage::Mixed,
        YearStage::Market,
        YearStage::Moved,
        YearStage::Finished,
    ];

    fn index(self) -> usize {
        self as usize
    }
}

#[derive(Clone)]
pub struct TaxSpec {
    pub yield_income_tax_rate: f64,
    pub capital_gain_tax: f64,
    pub yields: Vec<f64>,
    pub shares: Vec<(f64, f64, f64)>,
    pub basis_ratio: Vec<f64>,
}

pub struct YearSnap {
    pub bop: Vec<f64>,
    pub ptf1: Vec<f64>,
    pub ptf2: Vec<f64>,
    pub ptf3: Vec<f64>,
    pub ptf4: Vec<f64>,
    pub ptf5: Vec<f64>,
    pub contributions: f64,
    pub withdrawals: f64,
    pub cash_depletion: f64,
    pub shortfall: f64,
    pub available_after: f64,
    pub cash_replenishment: f64,
    pub gain: f64,
    pub tax: f64,
    pub yield_tax: f64,
    pub rebalance_tax: f64,
    pub ordinary_tax: f64,
    pub yield_base: f64,
    pub ordinary_base: f64,
    pub gain_base: f64,
    pub tax_basis: f64,
    pub segment_value: [f64; 3],
    pub yield_amount: Vec<f64>,
    pub yield_income: Vec<f64>,
}

pub struct TaxBooks {
    lines: Vec<Vec<f64>>,
    basis: Vec<f64>,
    targets: Vec<Vec<(usize, f64)>>,
    buffers: Vec<f64>,
    liquidity: usize,
    shortfall: usize,
    replenishment: usize,
    spec: TaxSpec,
}

pub fn parse_tax(reader: &mut super::Reader<'_>, n_assets: usize) -> Result<TaxSpec, String> {
    let yield_income_tax_rate = reader.f64()?;
    let capital_gain_tax = reader.f64()?;
    let mut yields = Vec::with_capacity(n_assets);
    let mut shares = Vec::with_capacity(n_assets);
    let mut basis_ratio = Vec::with_capacity(n_assets);
    for _ in 0..n_assets {
        yields.push(reader.f64()?);
        let taxable = reader.f64()?;
        let deferred = reader.f64()?;
        let free = reader.f64()?;
        shares.push((taxable, deferred, free));
        basis_ratio.push(reader.f64()?);
    }
    Ok(TaxSpec {
        yield_income_tax_rate,
        capital_gain_tax,
        yields,
        shares,
        basis_ratio,
    })
}

fn clip_rate(value: f64) -> f64 {
    if value <= 0.0 {
        0.0
    } else if value >= 0.99 {
        0.99
    } else {
        value
    }
}

fn shares_of(spec: &TaxSpec, index: usize) -> (f64, f64, f64) {
    if index >= spec.shares.len() {
        return (1.0, 0.0, 0.0);
    }
    let (taxable, deferred, free) = spec.shares[index];
    let sum = taxable + deferred + free;
    if sum <= 0.0 {
        return (1.0, 0.0, 0.0);
    }
    (taxable / sum, deferred / sum, free / sum)
}

fn segment_share(spec: &TaxSpec, index: usize, segment: TaxSegment) -> f64 {
    let (taxable, deferred, free) = shares_of(spec, index);
    match segment {
        TaxSegment::Taxable => taxable,
        TaxSegment::TaxDeferred => deferred,
        TaxSegment::TaxFree => free,
    }
}

fn target(mix: &[(usize, f64)], spec: &TaxSpec, segment: TaxSegment) -> Vec<(usize, f64)> {
    let mut weights = Vec::new();
    for (index, weight) in mix {
        let scaled = weight * segment_share(spec, *index, segment);
        if scaled > 0.0 {
            weights.push((*index, scaled));
        }
    }
    weights
}

impl TaxBooks {
    pub fn open(
        start: &[f64],
        rebalance_mix: &[(usize, f64)],
        spec: &TaxSpec,
        liquidity: usize,
        shortfall: usize,
        replenishment: usize,
    ) -> Self {
        let n_assets = start.len();
        let mut lines = vec![vec![0.0; n_assets]; TaxSegment::ALL.len()];
        let mut basis = vec![0.0; n_assets];
        for (index, value) in start.iter().enumerate() {
            let (taxable, deferred, free) = shares_of(spec, index);
            lines[TaxSegment::Taxable.index()][index] = value * taxable;
            lines[TaxSegment::TaxDeferred.index()][index] = value * deferred;
            lines[TaxSegment::TaxFree.index()][index] = value * free;
            let ratio = spec.basis_ratio.get(index).copied().unwrap_or(1.0);
            basis[index] = lines[TaxSegment::Taxable.index()][index] * ratio;
        }
        let targets = TaxSegment::ALL
            .into_iter()
            .map(|segment| target(rebalance_mix, spec, segment))
            .collect();
        let buffers = lines
            .iter()
            .map(|segment| {
                if liquidity < n_assets {
                    segment[liquidity]
                } else {
                    0.0
                }
            })
            .collect();
        Self {
            lines,
            basis,
            targets,
            buffers,
            liquidity,
            shortfall,
            replenishment,
            spec: spec.clone(),
        }
    }

    pub fn total(&self) -> f64 {
        self.lines.iter().map(|segment| total(segment)).sum()
    }

    pub fn advance(&mut self, flow: f64, returns: &[f64]) -> Result<YearSnap, String> {
        let n_assets = self.lines[TaxSegment::Taxable.index()].len();
        let flows = self.route(flow, returns);
        let mut stages = vec![vec![0.0; n_assets]; YearStage::ALL.len()];
        let mut contributions = 0.0;
        let mut withdrawals = 0.0;
        let mut depletion = 0.0;
        let mut gap = 0.0;
        let mut replenished = 0.0;
        let mut gain = 0.0;
        let mut sale_tax = 0.0;
        let mut yield_tax = 0.0;
        let mut rebalance_tax = 0.0;
        let mut ordinary_tax = 0.0;
        let mut yield_base = 0.0;
        let mut ordinary_base = 0.0;
        let mut gain_base = 0.0;
        let mut yield_amount = vec![0.0; n_assets];
        let mut yield_income = vec![0.0; n_assets];

        for segment in TaxSegment::ALL {
            let segment_flow = flows[segment.index()];
            let incoming = segment_flow.max(0.0);
            let outgoing = (-segment_flow).max(0.0);
            if incoming > 0.0 && segment == TaxSegment::Taxable {
                let cash = self.liquidity;
                self.basis[cash] += incoming;
            }
            let (bop, held, mixed, taken, short) = pre_return(
                &self.lines[segment.index()],
                segment_flow,
                self.liquidity,
                self.shortfall,
                &self.targets[segment.index()],
            )?;
            let mut segment_stage: [Vec<f64>; 6] = std::array::from_fn(|_| Vec::new());
            segment_stage[YearStage::Bop.index()] = bop;
            segment_stage[YearStage::Held.index()] = held;
            segment_stage[YearStage::Mixed.index()] = mixed;
            contributions += incoming;
            withdrawals += outgoing;
            depletion += taken;
            gap += short;
            if segment == TaxSegment::Taxable && outgoing > 0.0 {
                let (paid, updated, sold) = sale_tax_of(
                    &segment_stage[YearStage::Bop.index()],
                    &segment_stage[YearStage::Held.index()],
                    &self.basis,
                    clip_rate(self.spec.capital_gain_tax),
                );
                self.basis = updated;
                sale_tax += paid;
                gain_base += sold;
            } else if segment == TaxSegment::TaxDeferred && outgoing > 0.0 {
                ordinary_base += outgoing;
                ordinary_tax += outgoing * clip_rate(self.spec.yield_income_tax_rate);
            }
            let mut realized = 0.0;
            if segment == TaxSegment::Taxable {
                let (updated, pnl) = realize(
                    &segment_stage[YearStage::Held.index()],
                    &segment_stage[YearStage::Mixed.index()],
                    &self.basis,
                );
                self.basis = updated;
                realized += pnl;
            }
            segment_stage[YearStage::Market.index()] = segment_stage[YearStage::Mixed.index()]
                .iter()
                .enumerate()
                .map(|(index, value)| {
                    grow_sleeve(*value, returns.get(index).copied().unwrap_or(0.0))
                })
                .collect();
            let market_gain = total(&segment_stage[YearStage::Market.index()])
                - total(&segment_stage[YearStage::Mixed.index()]);
            gain += market_gain;
            let mut grown = segment_stage[YearStage::Market.index()].clone();
            if segment == TaxSegment::Taxable {
                let (next, next_basis, paid, income, amounts, incomes) = apply_yield(
                    &grown,
                    &self.basis,
                    &self.spec.yields,
                    clip_rate(self.spec.yield_income_tax_rate),
                );
                grown = next;
                self.basis = next_basis;
                yield_tax += paid;
                yield_base += income;
                yield_amount = amounts;
                yield_income = incomes;
            }
            let refill = if market_gain >= 0.0 {
                let refill =
                    (self.buffers[segment.index()] - grown[self.liquidity]).min(market_gain);
                segment_stage[YearStage::Moved.index()] = grown.clone();
                segment_stage[YearStage::Moved.index()][self.liquidity] += refill;
                segment_stage[YearStage::Moved.index()][self.replenishment] -= refill;
                segment_stage[YearStage::Finished.index()] =
                    segment_stage[YearStage::Moved.index()].clone();
                rebalance(
                    &mut segment_stage[YearStage::Finished.index()],
                    &self.targets[segment.index()],
                )?;
                if segment == TaxSegment::Taxable {
                    let (after_refill, refill_pnl) = realize(
                        &grown,
                        &segment_stage[YearStage::Moved.index()],
                        &self.basis,
                    );
                    let (updated, trade_pnl) = realize(
                        &segment_stage[YearStage::Moved.index()],
                        &segment_stage[YearStage::Finished.index()],
                        &after_refill,
                    );
                    self.basis = updated;
                    realized += refill_pnl + trade_pnl;
                }
                refill
            } else {
                segment_stage[YearStage::Moved.index()] = grown.clone();
                segment_stage[YearStage::Finished.index()] = grown;
                0.0
            };
            if segment == TaxSegment::Taxable {
                let taxed = realized.max(0.0);
                gain_base += taxed;
                let paid = clip_rate(self.spec.capital_gain_tax) * taxed;
                if paid > 0.0 {
                    segment_stage[YearStage::Finished.index()][self.liquidity] -= paid;
                    self.basis[self.liquidity] -= paid;
                    rebalance_tax += paid;
                    sale_tax += paid;
                }
            }
            replenished += refill;
            self.lines[segment.index()] = segment_stage[YearStage::Finished.index()].clone();
            for stage in YearStage::ALL {
                add(&mut stages[stage.index()], &segment_stage[stage.index()]);
            }
        }

        let available_after = stages[YearStage::Bop.index()][self.liquidity] - depletion;
        Ok(YearSnap {
            bop: stages[YearStage::Bop.index()].clone(),
            ptf1: stages[YearStage::Held.index()].clone(),
            ptf2: stages[YearStage::Mixed.index()].clone(),
            ptf3: stages[YearStage::Market.index()].clone(),
            ptf4: stages[YearStage::Moved.index()].clone(),
            ptf5: stages[YearStage::Finished.index()].clone(),
            contributions,
            withdrawals,
            cash_depletion: depletion,
            shortfall: gap,
            available_after,
            cash_replenishment: replenished,
            gain,
            tax: sale_tax + ordinary_tax + yield_tax,
            yield_tax,
            rebalance_tax,
            ordinary_tax,
            yield_base,
            ordinary_base,
            gain_base,
            tax_basis: self.basis.iter().sum(),
            segment_value: [
                self.lines[TaxSegment::Taxable.index()].iter().sum(),
                self.lines[TaxSegment::TaxDeferred.index()].iter().sum(),
                self.lines[TaxSegment::TaxFree.index()].iter().sum(),
            ],
            yield_amount,
            yield_income,
        })
    }

    /// One cent stays after the taxable sleeve pays its income tax and gains tax,
    /// when a later sleeve can take the rest of the spending.
    fn taxable_after_tax(&self, returns: &[f64], gross: f64) -> f64 {
        let segment = TaxSegment::Taxable;
        let mut basis = self.basis.clone();
        let lines = &self.lines[segment.index()];
        let Ok((bop, held, mixed, _taken, _short)) =
            pre_return(lines, -gross, self.liquidity, self.shortfall, &self.targets[segment.index()])
        else {
            return 0.0;
        };
        let (_paid, after_sale, _sold) =
            sale_tax_of(&bop, &held, &basis, clip_rate(self.spec.capital_gain_tax));
        basis = after_sale;
        let (after_mix, mix_pnl) = realize(&held, &mixed, &basis);
        basis = after_mix;
        let mut realized = mix_pnl;
        let market: Vec<f64> = mixed
            .iter()
            .enumerate()
            .map(|(index, value)| grow_sleeve(*value, returns.get(index).copied().unwrap_or(0.0)))
            .collect();
        let market_gain = total(&market) - total(&mixed);
        let (grown, after_yield, _paid, _income, _amounts, _incomes) = apply_yield(
            &market,
            &basis,
            &self.spec.yields,
            clip_rate(self.spec.yield_income_tax_rate),
        );
        basis = after_yield;
        let mut finished = if market_gain >= 0.0 {
            let refill = (self.buffers[segment.index()] - grown[self.liquidity]).min(market_gain);
            let mut moved = grown.clone();
            moved[self.liquidity] += refill;
            moved[self.replenishment] -= refill;
            let mut done = moved.clone();
            if rebalance(&mut done, &self.targets[segment.index()]).is_err() {
                return 0.0;
            }
            let (after_refill, refill_pnl) = realize(&grown, &moved, &basis);
            let (_updated, trade_pnl) = realize(&moved, &done, &after_refill);
            realized += refill_pnl + trade_pnl;
            done
        } else {
            grown
        };
        let paid = clip_rate(self.spec.capital_gain_tax) * realized.max(0.0);
        if paid > 0.0 {
            finished[self.liquidity] -= paid;
        }
        total(&finished)
    }

    fn taxable_room(&self, returns: &[f64]) -> f64 {
        let value = total(&self.lines[TaxSegment::Taxable.index()]).max(0.0);
        let keep = 0.01_f64.min(value);
        if value <= 0.0 || self.taxable_after_tax(returns, 0.0) < keep {
            return 0.0;
        }
        if self.taxable_after_tax(returns, value) >= keep {
            return value;
        }
        let mut low = 0.0;
        let mut high = value;
        for _ in 0..48 {
            let mid = (low + high) / 2.0;
            if self.taxable_after_tax(returns, mid) >= keep {
                low = mid;
            } else {
                high = mid;
            }
        }
        if self.taxable_after_tax(returns, low) < keep {
            0.0
        } else {
            low
        }
    }

    fn route(&self, flow: f64, returns: &[f64]) -> Vec<f64> {
        if flow >= 0.0 {
            return vec![flow, 0.0, 0.0];
        }
        let mut need = -flow;
        let mut grosses = [0.0, 0.0, 0.0];
        let mut active: Vec<TaxSegment> = TaxSegment::ALL
            .into_iter()
            .filter(|segment| total(&self.lines[segment.index()]) > 1e-8)
            .collect();
        if active.is_empty() {
            active.push(TaxSegment::Taxable);
        }
        let last = *active.last().unwrap_or(&TaxSegment::Taxable);
        for segment in active {
            if need <= 1e-6 {
                break;
            }
            let mut gross = self.gross_for(segment, need, segment == last);
            if segment == TaxSegment::Taxable && segment != last {
                gross = gross.min(self.taxable_room(returns));
            }
            grosses[segment.index()] = gross;
            need -= self.net_of(segment, gross);
        }
        if need > 1e-4 {
            grosses[TaxSegment::Taxable.index()] += self.gross_for(TaxSegment::Taxable, need, true);
        }
        grosses.iter().map(|amount| -amount).collect()
    }

    fn net_of(&self, segment: TaxSegment, gross: f64) -> f64 {
        if gross <= 0.0 {
            return 0.0;
        }
        if segment == TaxSegment::TaxDeferred {
            return gross * (1.0 - clip_rate(self.spec.yield_income_tax_rate));
        }
        if segment == TaxSegment::TaxFree || self.spec.capital_gain_tax <= 0.0 {
            return gross;
        }
        let lines = &self.lines[segment.index()];
        let (_bop, held, _mixed, _taken, _short) =
            pre_return(lines, -gross, self.liquidity, self.shortfall, &[]).unwrap_or_else(|_| {
                (lines.clone(), lines.clone(), lines.clone(), 0.0, 0.0)
            });
        let (tax, _basis, _gain) =
            sale_tax_of(lines, &held, &self.basis, clip_rate(self.spec.capital_gain_tax));
        gross - tax
    }

    fn gross_for(&self, segment: TaxSegment, need: f64, allow_negative: bool) -> f64 {
        if need <= 1e-8 {
            return 0.0;
        }
        let value = total(&self.lines[segment.index()]).max(0.0);
        let mut gross = if segment == TaxSegment::TaxDeferred && self.spec.yield_income_tax_rate > 0.0
        {
            need / (1.0 - clip_rate(self.spec.yield_income_tax_rate))
        } else if segment == TaxSegment::Taxable && self.spec.capital_gain_tax > 0.0 {
            let mut low = need;
            let mut high = need / (1.0 - clip_rate(self.spec.capital_gain_tax));
            for _ in 0..48 {
                let mid = (low + high) / 2.0;
                if self.net_of(segment, mid) >= need - 1e-6 {
                    high = mid;
                } else {
                    low = mid;
                }
            }
            high
        } else {
            need
        };
        if !allow_negative {
            gross = gross.min(value);
        }
        gross
    }
}

fn pre_return(
    lines: &[f64],
    flow: f64,
    liquidity: usize,
    shortfall: usize,
    mix: &[(usize, f64)],
) -> Result<(Vec<f64>, Vec<f64>, Vec<f64>, f64, f64), String> {
    let contributions = flow.max(0.0);
    let withdrawals = (-flow).max(0.0);
    let mut bop = lines.to_vec();
    bop[liquidity] += contributions;
    let depletion = withdrawals.min(bop[liquidity].max(0.0));
    let gap = withdrawals - depletion;
    let mut held = bop.clone();
    held[liquidity] -= depletion;
    held[shortfall] -= gap;
    let mut mixed = held.clone();
    rebalance(&mut mixed, mix)?;
    Ok((bop, held, mixed, depletion, gap))
}

fn sale_tax_of(before: &[f64], after: &[f64], basis: &[f64], gains: f64) -> (f64, Vec<f64>, f64) {
    let mut tax = 0.0;
    let mut base = 0.0;
    let mut updated = basis.to_vec();
    for (index, start) in before.iter().enumerate() {
        let sold = start - after[index];
        if sold <= 1e-12 || *start <= 1e-12 {
            continue;
        }
        let fraction = (sold / start).min(1.0);
        let gain = fraction * (start - basis[index]);
        if gain > 0.0 {
            tax += gains * gain;
            base += gain;
        }
        updated[index] = basis[index] * (1.0 - fraction);
    }
    (tax, updated, base)
}

fn realize(before: &[f64], after: &[f64], basis: &[f64]) -> (Vec<f64>, f64) {
    let mut updated = basis.to_vec();
    let mut realized = 0.0;
    for (index, end) in after.iter().enumerate() {
        let start = before.get(index).copied().unwrap_or(0.0);
        let delta = end - start;
        if delta < -1e-9 && start > 1e-12 {
            let fraction = (-delta / start).min(1.0);
            let removed = updated[index] * fraction;
            realized += start * fraction - removed;
            updated[index] -= removed;
        } else if delta > 1e-9 {
            updated[index] += delta;
        }
    }
    (updated, realized)
}

fn apply_yield(
    lines: &[f64],
    basis: &[f64],
    yields: &[f64],
    ordinary: f64,
) -> (Vec<f64>, Vec<f64>, f64, f64, Vec<f64>, Vec<f64>) {
    let mut updated = lines.to_vec();
    let mut updated_basis = basis.to_vec();
    let mut amounts = vec![0.0; lines.len()];
    let mut incomes = vec![0.0; lines.len()];
    let mut tax = 0.0;
    let mut base = 0.0;
    for (index, yield_rate) in yields.iter().enumerate() {
        if index >= updated.len() || *yield_rate <= 0.0 || updated[index] <= 0.0 {
            continue;
        }
        let income = updated[index] * yield_rate;
        amounts[index] = updated[index];
        incomes[index] = income;
        let paid = updated[index].min(ordinary * income);
        updated[index] -= paid;
        updated_basis[index] += income;
        tax += paid;
        base += income;
    }
    (updated, updated_basis, tax, base, amounts, incomes)
}

fn add(into: &mut [f64], lines: &[f64]) {
    for (index, value) in lines.iter().enumerate() {
        into[index] += *value;
    }
}
