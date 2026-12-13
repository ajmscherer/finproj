//! Three tax segments inside one portfolio year.
//!
//! This matches `code/tax_books.py`. A spec without a tax block never enters here.

use super::{grow_sleeve, rebalance, total};

#[derive(Clone)]
pub struct TaxSpec {
    pub ordinary: f64,
    pub gains: f64,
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
    let ordinary = reader.f64()?;
    let gains = reader.f64()?;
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
        ordinary,
        gains,
        yields,
        shares,
        basis_ratio,
    })
}

fn rate(value: f64) -> f64 {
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

fn target(mix: &[(usize, f64)], spec: &TaxSpec, segment: usize) -> Vec<(usize, f64)> {
    let mut weights = Vec::new();
    for (index, weight) in mix {
        let share = match segment {
            0 => shares_of(spec, *index).0,
            1 => shares_of(spec, *index).1,
            _ => shares_of(spec, *index).2,
        };
        let scaled = weight * share;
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
        let width = start.len();
        let mut lines = vec![vec![0.0; width]; 3];
        let mut basis = vec![0.0; width];
        for (index, value) in start.iter().enumerate() {
            let (taxable, deferred, free) = shares_of(spec, index);
            lines[0][index] = value * taxable;
            lines[1][index] = value * deferred;
            lines[2][index] = value * free;
            let ratio = spec.basis_ratio.get(index).copied().unwrap_or(1.0);
            basis[index] = lines[0][index] * ratio;
        }
        let targets = (0..3)
            .map(|segment| target(rebalance_mix, spec, segment))
            .collect();
        let buffers = lines
            .iter()
            .map(|segment| {
                if liquidity < width {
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
        let width = self.lines[0].len();
        let flows = self.route(flow);
        let mut stages = vec![vec![0.0; width]; 6];
        let mut contributions = 0.0;
        let mut withdrawals = 0.0;
        let mut depletion = 0.0;
        let mut gap = 0.0;
        let mut replenished = 0.0;
        let mut gain = 0.0;
        let mut sale_tax = 0.0;
        let mut yield_tax = 0.0;

        for (segment, segment_flow) in flows.into_iter().enumerate() {
            let incoming = segment_flow.max(0.0);
            let outgoing = (-segment_flow).max(0.0);
            if incoming > 0.0 && segment == 0 {
                let cash = self.liquidity;
                self.basis[cash] += incoming;
            }
            let (bop, held, mixed, taken, short) = pre_return(
                &self.lines[segment],
                segment_flow,
                self.liquidity,
                self.shortfall,
                &self.targets[segment],
            )?;
            contributions += incoming;
            withdrawals += outgoing;
            depletion += taken;
            gap += short;
            if segment == 0 && outgoing > 0.0 {
                let (paid, updated) = sale_tax_of(&bop, &held, &self.basis, rate(self.spec.gains));
                self.basis = updated;
                sale_tax += paid;
            } else if segment == 1 && outgoing > 0.0 {
                sale_tax += outgoing * rate(self.spec.ordinary);
            }
            if segment == 0 {
                self.basis = transfer_basis(&held, &mixed, &self.basis);
            }
            let mut market = mixed.clone();
            for (index, value) in market.iter_mut().enumerate() {
                let asset_return = returns.get(index).copied().unwrap_or(0.0);
                *value = grow_sleeve(*value, asset_return);
            }
            let market_gain = total(&market) - total(&mixed);
            gain += market_gain;
            let mut grown = market.clone();
            if segment == 0 {
                let (next, next_basis, paid) =
                    apply_yield(&grown, &self.basis, &self.spec.yields, rate(self.spec.ordinary));
                grown = next;
                self.basis = next_basis;
                yield_tax += paid;
            }
            let (moved, finished, refill) = if market_gain >= 0.0 {
                let refill = (self.buffers[segment] - grown[self.liquidity]).min(market_gain);
                let mut moved = grown.clone();
                moved[self.liquidity] += refill;
                moved[self.replenishment] -= refill;
                let mut finished = moved.clone();
                rebalance(&mut finished, &self.targets[segment])?;
                if segment == 0 {
                    self.basis = transfer_basis(&grown, &finished, &self.basis);
                }
                (moved, finished, refill)
            } else {
                (grown.clone(), grown, 0.0)
            };
            replenished += refill;
            self.lines[segment] = finished.clone();
            add(&mut stages[0], &bop);
            add(&mut stages[1], &held);
            add(&mut stages[2], &mixed);
            add(&mut stages[3], &market);
            add(&mut stages[4], &moved);
            add(&mut stages[5], &finished);
        }

        let available_after = stages[0][self.liquidity] - depletion;
        Ok(YearSnap {
            bop: stages[0].clone(),
            ptf1: stages[1].clone(),
            ptf2: stages[2].clone(),
            ptf3: stages[3].clone(),
            ptf4: stages[4].clone(),
            ptf5: stages[5].clone(),
            contributions,
            withdrawals,
            cash_depletion: depletion,
            shortfall: gap,
            available_after,
            cash_replenishment: replenished,
            gain,
            tax: sale_tax + yield_tax,
            yield_tax,
        })
    }

    fn route(&self, flow: f64) -> Vec<f64> {
        if flow >= 0.0 {
            return vec![flow, 0.0, 0.0];
        }
        let mut need = -flow;
        let mut grosses = [0.0, 0.0, 0.0];
        let mut active: Vec<usize> = self
            .lines
            .iter()
            .enumerate()
            .filter(|(_, lines)| total(lines) > 1e-8)
            .map(|(index, _)| index)
            .collect();
        if active.is_empty() {
            active.push(0);
        }
        let last = *active.last().unwrap_or(&0);
        for index in active {
            if need <= 1e-6 {
                break;
            }
            let gross = self.gross_for(index, need, index == last);
            grosses[index] = gross;
            need -= self.net_of(index, gross);
        }
        if need > 1e-4 {
            grosses[0] += self.gross_for(0, need, true);
        }
        grosses.iter().map(|amount| -amount).collect()
    }

    fn net_of(&self, segment: usize, gross: f64) -> f64 {
        if gross <= 0.0 {
            return 0.0;
        }
        if segment == 1 {
            return gross * (1.0 - rate(self.spec.ordinary));
        }
        if segment == 2 || self.spec.gains <= 0.0 {
            return gross;
        }
        let (_bop, held, _mixed, _taken, _short) =
            pre_return(&self.lines[segment], -gross, self.liquidity, self.shortfall, &[])
                .unwrap_or_else(|_| {
                    (
                        self.lines[segment].clone(),
                        self.lines[segment].clone(),
                        self.lines[segment].clone(),
                        0.0,
                        0.0,
                    )
                });
        let (tax, _basis) = sale_tax_of(&self.lines[segment], &held, &self.basis, rate(self.spec.gains));
        gross - tax
    }

    fn gross_for(&self, segment: usize, need: f64, allow_negative: bool) -> f64 {
        if need <= 1e-8 {
            return 0.0;
        }
        let value = total(&self.lines[segment]).max(0.0);
        let mut gross = if segment == 1 && self.spec.ordinary > 0.0 {
            need / (1.0 - rate(self.spec.ordinary))
        } else if segment == 0 && self.spec.gains > 0.0 {
            let mut low = need;
            let mut high = need / (1.0 - rate(self.spec.gains));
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

fn sale_tax_of(before: &[f64], after: &[f64], basis: &[f64], gains: f64) -> (f64, Vec<f64>) {
    let mut tax = 0.0;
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
        }
        updated[index] = basis[index] * (1.0 - fraction);
    }
    (tax, updated)
}

fn transfer_basis(before: &[f64], after: &[f64], basis: &[f64]) -> Vec<f64> {
    let mut updated = basis.to_vec();
    let mut released = 0.0;
    let mut increases: Vec<(usize, f64)> = Vec::new();
    for (index, end) in after.iter().enumerate() {
        let delta = end - before[index];
        if delta < -1e-9 && before[index] > 1e-12 {
            let fraction = (-delta / before[index]).min(1.0);
            released += updated[index] * fraction;
            updated[index] *= 1.0 - fraction;
        } else if delta > 1e-9 {
            increases.push((index, delta));
        }
    }
    let added: f64 = increases.iter().map(|(_, amount)| *amount).sum();
    if added > 0.0 {
        for (index, amount) in increases {
            updated[index] += released * amount / added;
        }
    }
    updated
}

fn apply_yield(
    lines: &[f64],
    basis: &[f64],
    yields: &[f64],
    ordinary: f64,
) -> (Vec<f64>, Vec<f64>, f64) {
    let mut updated = lines.to_vec();
    let mut updated_basis = basis.to_vec();
    let mut tax = 0.0;
    for (index, yield_rate) in yields.iter().enumerate() {
        if index >= updated.len() || *yield_rate <= 0.0 || updated[index] <= 0.0 {
            continue;
        }
        let income = updated[index] * yield_rate;
        let paid = updated[index].min(ordinary * income);
        updated[index] -= paid;
        updated_basis[index] += income;
        tax += paid;
    }
    (updated, updated_basis, tax)
}

fn add(into: &mut [f64], lines: &[f64]) {
    for (index, value) in lines.iter().enumerate() {
        into[index] += *value;
    }
}
