//! One Monte Carlo projection, matching `Projection` in `code/inv_proj.py`.
//!
//! The packed input (little-endian) is:
//! `b"FPR1"`, `u32` asset count, `u32` years, `u32` projections in this call,
//! `u32` index of the first projection (0-based, so seeds stay aligned),
//! `u64` master seed,
//! `f64` initial capital, `f64` cash buffer, `u32` liquidity / shortfall / replenishment
//! indexes, `u32` mix count, then mix pairs (`u32` index, `f64` weight,
//! `u8` rebalance flag: `1` is pulled back to its weight during the year,
//! `0` keeps its balance and still earns its return),
//! then for each asset `u32` segment count and segments (`u32` from_year, `f64` mu, `f64` sigma),
//! then `u32` correlation count and triples (`u32` i, `u32` j, `f64` rho),
//! then `u32` flow mode (`0` = one shared vector of `years` f64s,
//! `1` = `projections * years` f64s, projection by projection).
//!
//! `b"FPR2"` is the same prefix, then an inflation block: `f64` mu, `f64` sigma,
//! `f64` phi, `u32` correlation count and pairs (`u32` asset, `f64` rho),
//! `u32` series mode (`0` shared, `1` repeated per projection), `u32` series
//! count, then each series as `i32` start index (0-based, negative if the
//! stream began before the study) and `years` f64 base amounts. `FPR1` has
//! no inflation block. Sigma of zero does not draw a shock.
//!
//! `b"FPR3"` is the same prefix, then `u32` inflation flag (`1` means the
//! FPR2 inflation block follows, `0` means it does not), then a wealth-rate
//! block: `u32` mode (`0` = one shared vector of `years` f64 fractions,
//! `1` = `projections * years` fractions) and those fractions. A missing
//! block is a rate of zero. The fraction applies to opening portfolio value,
//! before that year's flows and returns. A non-positive opening value
//! contributes zero.
//!
//! `b"FPR4"` is an FPR3 layout (inflation flag and wealth block, zeros when
//! unused) plus a tax block: `f64` ordinary rate, `f64` gains rate, then per
//! asset `f64` income yield, taxable share, deferred share, tax-free share,
//! and basis ratio. Rates and yields are fractions. The block is omitted
//! unless tax is active, so an FPR1, FPR2, or FPR3 spec is unchanged.
//!
//! An optional trailer asks the engine to also write `output.csv` and
//! `audit.txt`: `u32` name count, then each display name as `u32` byte
//! length plus UTF-8, then `u32` append (`0` creates the files and writes
//! the header, `1` appends rows), then the CSV path and the audit path.
//! A length of zero skips that file.

use std::collections::HashSet;
use std::fs::{File, OpenOptions};
use std::io::{BufWriter, Write};
use std::os::raw::c_void;

use crate::py_random::PyRandom;

const STREAM_RETURNS: u64 = 1;
const STREAM_INFLATION: u64 = 3;
const MAX_CELLS: usize = 50_000_000;

#[path = "tax.rs"]
mod tax;

pub fn mix_seed(master: u64, stream: u64, projection_id: u64) -> u64 {
    let mut x = master.wrapping_add(0x9E3779B97F4A7C15);
    x ^= stream.wrapping_mul(0xBF58476D1CE4E5B9);
    x ^= projection_id.wrapping_mul(0x94D049BB133111EB);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D049BB133111EB);
    x ^ (x >> 31)
}

struct Spec {
    n_assets: usize,
    n_years: usize,
    n_projections: usize,
    /// 0-based index of the first projection in this call.
    start_projection: usize,
    rng_seed: u64,
    initial_capital: f64,
    cash_buffer: f64,
    liquidity: usize,
    shortfall: usize,
    replenishment: usize,
    mix: Vec<(usize, f64)>,
    /// Subset of `mix` whose flag is on. Empty means leave every line alone.
    rebalance_mix: Vec<(usize, f64)>,
    mu: Vec<Vec<f64>>,
    sigma: Vec<Vec<f64>>,
    cholesky: Vec<Vec<f64>>,
    /// `None` means one shared schedule lives in `flows`.
    per_projection_flows: bool,
    flows: Vec<f64>,
    inflation: Option<InflationBlock>,
    /// Empty means no percentage-of-wealth schedule.
    per_projection_wealth: bool,
    wealth_rates: Vec<f64>,
    tax: Option<tax::TaxSpec>,
    names: Vec<String>,
    csv_path: Option<String>,
    audit_path: Option<String>,
    append_outputs: bool,
}

struct IndexedSeries {
    start_index: i32,
    bases: Vec<f64>,
}

struct InflationBlock {
    mu: f64,
    sigma: f64,
    phi: f64,
    sigma_eps: f64,
    correlated: bool,
    joint: Vec<Vec<f64>>,
    per_projection: bool,
    n_series: usize,
    series: Vec<IndexedSeries>,
}

struct Reader<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Reader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, at: 0 }
    }

    fn take(&mut self, n: usize) -> Result<&'a [u8], String> {
        let end = self
            .at
            .checked_add(n)
            .ok_or_else(|| "truncated spec".to_string())?;
        if end > self.data.len() {
            return Err("truncated spec".to_string());
        }
        let slice = &self.data[self.at..end];
        self.at = end;
        Ok(slice)
    }

    fn u8(&mut self) -> Result<u8, String> {
        Ok(self.take(1)?[0])
    }

    fn i32(&mut self) -> Result<i32, String> {
        let bytes: [u8; 4] = self
            .take(4)?
            .try_into()
            .map_err(|_| "truncated spec".to_string())?;
        Ok(i32::from_le_bytes(bytes))
    }

    fn u32(&mut self) -> Result<u32, String> {
        let bytes: [u8; 4] = self
            .take(4)?
            .try_into()
            .map_err(|_| "truncated spec".to_string())?;
        Ok(u32::from_le_bytes(bytes))
    }

    fn u64(&mut self) -> Result<u64, String> {
        let bytes: [u8; 8] = self
            .take(8)?
            .try_into()
            .map_err(|_| "truncated spec".to_string())?;
        Ok(u64::from_le_bytes(bytes))
    }

    fn f64(&mut self) -> Result<f64, String> {
        let bytes: [u8; 8] = self
            .take(8)?
            .try_into()
            .map_err(|_| "truncated spec".to_string())?;
        Ok(f64::from_le_bytes(bytes))
    }

    fn string(&mut self) -> Result<String, String> {
        let len = self.u32()? as usize;
        if len > 1_048_576 {
            return Err("string in spec is too long".to_string());
        }
        let bytes = self.take(len)?.to_vec();
        String::from_utf8(bytes).map_err(|_| "spec string is not utf-8".to_string())
    }
}

fn checked_index(index: u32, n: usize, label: &str) -> Result<usize, String> {
    let index = index as usize;
    if index >= n {
        return Err(format!("{label} index {index} is outside 0..{n}"));
    }
    Ok(index)
}

fn cholesky(matrix: &[Vec<f64>]) -> Result<Vec<Vec<f64>>, String> {
    let n = matrix.len();
    let mut lower = vec![vec![0.0; n]; n];
    for i in 0..n {
        for j in 0..=i {
            let mut scale = 0.0;
            for k in 0..j {
                scale += lower[i][k] * lower[j][k];
            }
            if i == j {
                let value = matrix[i][i] - scale;
                if value <= 0.0 {
                    return Err(format!(
                        "Correlation matrix is not positive definite (failed at diagonal index {i})"
                    ));
                }
                lower[i][j] = value.sqrt();
            } else {
                lower[i][j] = (matrix[i][j] - scale) / lower[j][j];
            }
        }
    }
    Ok(lower)
}

fn parse_spec(data: &[u8]) -> Result<Spec, String> {
    if data.len() < 4
        || (&data[..4] != b"FPR1"
            && &data[..4] != b"FPR2"
            && &data[..4] != b"FPR3"
            && &data[..4] != b"FPR4")
    {
        return Err("unrecognized engine spec".to_string());
    }
    let fpr4 = &data[..4] == b"FPR4";
    let fpr3 = &data[..4] == b"FPR3" || fpr4;
    let fpr2 = &data[..4] == b"FPR2";
    let mut reader = Reader::new(&data[4..]);
    let n_assets = reader.u32()? as usize;
    let n_years = reader.u32()? as usize;
    let n_projections = reader.u32()? as usize;
    let start_projection = reader.u32()? as usize;
    if n_assets == 0 {
        return Err("at least one asset is required".to_string());
    }
    if n_assets > 256 {
        return Err("too many assets".to_string());
    }
    if n_years == 0 {
        return Err("horizon must be at least 1 year".to_string());
    }
    let cells = n_projections
        .checked_mul(n_years)
        .ok_or_else(|| "too many projection values".to_string())?;
    if cells > MAX_CELLS {
        return Err("too many projection values".to_string());
    }
    let rng_seed = reader.u64()?;
    let initial_capital = reader.f64()?;
    let cash_buffer = reader.f64()?;
    let liquidity = checked_index(reader.u32()?, n_assets, "liquidity")?;
    let shortfall = checked_index(reader.u32()?, n_assets, "shortfall")?;
    let replenishment = checked_index(reader.u32()?, n_assets, "replenishment")?;

    let n_mix = reader.u32()? as usize;
    if n_mix == 0 {
        return Err("risk mix is empty".to_string());
    }
    let mut mix = Vec::with_capacity(n_mix);
    let mut rebalance_mix = Vec::with_capacity(n_mix);
    for _ in 0..n_mix {
        let index = checked_index(reader.u32()?, n_assets, "mix")?;
        let weight = reader.f64()?;
        let participates = reader.u8()? != 0;
        mix.push((index, weight));
        if participates {
            rebalance_mix.push((index, weight));
        }
    }

    let mut mu = vec![vec![0.0; n_years]; n_assets];
    let mut sigma = vec![vec![0.0; n_years]; n_assets];
    for asset in 0..n_assets {
        let n_segments = reader.u32()? as usize;
        if n_segments == 0 {
            return Err(format!("asset {asset} has no return distribution"));
        }
        let mut segments = Vec::with_capacity(n_segments);
        for _ in 0..n_segments {
            let from_year = reader.u32()? as usize;
            if from_year < 1 {
                return Err(format!("asset {asset} has from_year {from_year}"));
            }
            segments.push((from_year, reader.f64()?, reader.f64()?));
        }
        let mut filled = vec![false; n_years];
        // Same window walk as init_distrib: later segments in the list are applied
        // first and claim years from their from_year up to the previous boundary.
        let mut upper = n_years + 1;
        for (from_year, seg_mu, seg_sigma) in segments.into_iter().rev() {
            let start = from_year.max(1);
            if start < upper {
                for year in start..upper {
                    if (1..=n_years).contains(&year) {
                        mu[asset][year - 1] = seg_mu;
                        sigma[asset][year - 1] = seg_sigma;
                        filled[year - 1] = true;
                    }
                }
            }
            upper = from_year;
        }
        if filled.iter().any(|ok| !ok) {
            return Err(format!(
                "asset {asset} does not cover every year of the horizon"
            ));
        }
    }

    let n_corr = reader.u32()? as usize;
    let mut matrix = vec![vec![0.0; n_assets]; n_assets];
    for i in 0..n_assets {
        matrix[i][i] = 1.0;
    }
    for _ in 0..n_corr {
        let i = checked_index(reader.u32()?, n_assets, "correlation")?;
        let j = checked_index(reader.u32()?, n_assets, "correlation")?;
        let rho = reader.f64()?;
        matrix[i][j] = rho;
        matrix[j][i] = rho;
    }
    let cholesky = cholesky(&matrix)?;

    let flow_mode = reader.u32()?;
    let per_projection_flows = match flow_mode {
        0 => false,
        1 => true,
        _ => return Err(format!("unknown flow mode {flow_mode}")),
    };
    let n_flows = if per_projection_flows { cells } else { n_years };
    let mut flows = Vec::with_capacity(n_flows);
    for _ in 0..n_flows {
        flows.push(reader.f64()?);
    }
    let inflation = if fpr2 {
        Some(parse_inflation(&mut reader, &matrix, n_assets, n_years, n_projections)?)
    } else if fpr3 {
        match reader.u32()? {
            0 => None,
            1 => Some(parse_inflation(&mut reader, &matrix, n_assets, n_years, n_projections)?),
            other => return Err(format!("unknown inflation flag {other}")),
        }
    } else {
        None
    };
    let wealth = if fpr3 {
        parse_wealth(&mut reader, n_years, n_projections)?
    } else {
        WealthBlock::default()
    };
    let tax = if fpr4 {
        Some(tax::parse_tax(&mut reader, n_assets)?)
    } else {
        None
    };
    let (names, csv_path, audit_path, append_outputs) = if reader.at == reader.data.len() {
        (Vec::new(), None, None, false)
    } else {
        let name_count = reader.u32()? as usize;
        if name_count != n_assets {
            return Err(format!(
                "expected {n_assets} asset names, spec has {name_count}"
            ));
        }
        let mut names = Vec::with_capacity(name_count);
        for _ in 0..name_count {
            names.push(reader.string()?);
        }
        let append_outputs = reader.u32()? != 0;
        let csv_path = {
            let path = reader.string()?;
            if path.is_empty() { None } else { Some(path) }
        };
        let audit_path = {
            let path = reader.string()?;
            if path.is_empty() { None } else { Some(path) }
        };
        if reader.at != reader.data.len() {
            return Err("spec has trailing bytes".to_string());
        }
        (names, csv_path, audit_path, append_outputs)
    };

    Ok(Spec {
        n_assets,
        n_years,
        n_projections,
        start_projection,
        rng_seed,
        initial_capital,
        cash_buffer,
        liquidity,
        shortfall,
        replenishment,
        mix,
        rebalance_mix,
        mu,
        sigma,
        cholesky,
        per_projection_flows,
        flows,
        inflation,
        per_projection_wealth: wealth.per_projection,
        wealth_rates: wealth.rates,
        tax,
        names,
        csv_path,
        audit_path,
        append_outputs,
    })
}

struct WealthBlock {
    per_projection: bool,
    rates: Vec<f64>,
}

impl Default for WealthBlock {
    fn default() -> Self {
        Self {
            per_projection: false,
            rates: Vec::new(),
        }
    }
}

fn parse_wealth(
    reader: &mut Reader<'_>,
    n_years: usize,
    n_projections: usize,
) -> Result<WealthBlock, String> {
    let per_projection = match reader.u32()? {
        0 => false,
        1 => true,
        other => return Err(format!("unknown wealth rate mode {other}")),
    };
    let n_rates = if per_projection {
        n_projections * n_years
    } else {
        n_years
    };
    let mut rates = Vec::with_capacity(n_rates);
    for _ in 0..n_rates {
        rates.push(reader.f64()?);
    }
    Ok(WealthBlock {
        per_projection,
        rates,
    })
}

fn wealth_rate_for(spec: &Spec, projection: usize, year: usize) -> f64 {
    if spec.wealth_rates.is_empty() {
        return 0.0;
    }
    if spec.per_projection_wealth {
        spec.wealth_rates[projection * spec.n_years + year]
    } else {
        spec.wealth_rates[year]
    }
}

/// Dollar flow plus the percentage of opening value. A non-positive opening contributes nothing.
fn apply_wealth(flow: f64, opening: f64, rate: f64) -> f64 {
    let dollars = if opening <= 0.0 { 0.0 } else { opening * rate };
    flow + dollars
}

fn parse_inflation(
    reader: &mut Reader<'_>,
    asset_corr: &[Vec<f64>],
    n_assets: usize,
    n_years: usize,
    n_projections: usize,
) -> Result<InflationBlock, String> {
    let mu = reader.f64()?;
    let sigma = reader.f64()?;
    let phi = reader.f64()?;
    if sigma < 0.0 {
        return Err("inflation sigma must be zero or positive".to_string());
    }
    if phi.abs() >= 1.0 {
        return Err("inflation memory must be between -1 and 1, not including the ends".to_string());
    }
    let n_rho = reader.u32()? as usize;
    let mut rhos = vec![0.0; n_assets];
    for _ in 0..n_rho {
        let asset = checked_index(reader.u32()?, n_assets, "inflation correlation")?;
        let rho = reader.f64()?;
        if !(-1.0..=1.0).contains(&rho) {
            return Err("inflation correlation must be from -1 to 1".to_string());
        }
        rhos[asset] = rho;
    }
    let correlated = sigma > 0.0 && rhos.iter().any(|rho| *rho != 0.0);
    let joint = if correlated {
        // Inflation is first so its shock can move the asset returns.
        // A lower-triangular factor with inflation last would leave those
        // returns on the old path.
        let width = n_assets + 1;
        let mut widened = vec![vec![0.0; width]; width];
        widened[0][0] = 1.0;
        for i in 0..n_assets {
            for j in 0..n_assets {
                widened[i + 1][j + 1] = asset_corr[i][j];
            }
            widened[0][i + 1] = rhos[i];
            widened[i + 1][0] = rhos[i];
        }
        cholesky(&widened)?
    } else {
        Vec::new()
    };
    let per_projection = match reader.u32()? {
        0 => false,
        1 => true,
        other => return Err(format!("unknown inflation series mode {other}")),
    };
    let n_series = reader.u32()? as usize;
    let blocks = if per_projection {
        n_projections * n_series
    } else {
        n_series
    };
    let mut series = Vec::with_capacity(blocks);
    for _ in 0..blocks {
        let start_index = reader.i32()?;
        let mut bases = Vec::with_capacity(n_years);
        for _ in 0..n_years {
            bases.push(reader.f64()?);
        }
        series.push(IndexedSeries { start_index, bases });
    }
    let sigma_eps = if sigma == 0.0 {
        0.0
    } else {
        sigma * (1.0 - phi * phi).sqrt()
    };
    Ok(InflationBlock {
        mu,
        sigma,
        phi,
        sigma_eps,
        correlated,
        joint,
        per_projection,
        n_series,
        series,
    })
}

fn series_slice(block: &InflationBlock, projection: usize) -> &[IndexedSeries] {
    if block.per_projection {
        let start = projection * block.n_series;
        &block.series[start..start + block.n_series]
    } else {
        &block.series
    }
}

fn series_level(start_index: i32, year: i32, pi: &[f64], mu: f64) -> f64 {
    if year <= start_index {
        return 1.0;
    }
    let mut level = 1.0;
    let mut step = start_index;
    while step < year {
        let rate = if step >= 0 {
            pi.get(step as usize).copied().unwrap_or(mu)
        } else {
            mu
        };
        level *= 1.0 + rate / 100.0;
        step += 1;
    }
    level
}

fn indexed_cash(spec: &Spec, projection: usize, year: usize, pi: &[f64]) -> f64 {
    let Some(block) = spec.inflation.as_ref() else {
        return 0.0;
    };
    let mut extra = 0.0;
    for series in series_slice(block, projection) {
        let base = series.bases[year];
        if base != 0.0 {
            extra += base * series_level(series.start_index, year as i32, pi, block.mu);
        }
    }
    extra
}

fn joint_factor(joint: &[Vec<f64>], row: usize, z: &[f64], z_inf: f64) -> f64 {
    let mut acc = joint[row][0] * z_inf;
    for (col, shock) in z.iter().enumerate() {
        acc += joint[row][col + 1] * shock;
    }
    acc
}

fn total(lines: &[f64]) -> f64 {
    let mut value = 0.0;
    for line in lines {
        value += *line;
    }
    value
}

// Rebalance the portfolio to the given mix.
fn rebalance(lines: &mut [f64], mix: &[(usize, f64)]) -> Result<(), String> {
    if mix.is_empty() {
        return Ok(());
    }
    let mut portfolio_value = 0.0;
    let mut weight = 0.0;
    for (index, mix_weight) in mix {
        portfolio_value += lines[*index];
        weight += *mix_weight;
    }
    if weight == 0.0 {
        return Ok(());
    }
    for (index, mix_weight) in mix {
        lines[*index] = portfolio_value * mix_weight / weight;
    }
    Ok(())
}

// Initialize the portfolio to the starting values.
fn starting_portfolio(spec: &Spec) -> Result<Vec<f64>, String> {
    starting_portfolio_with(spec, &spec.mix)
}

fn starting_portfolio_with(spec: &Spec, mix: &[(usize, f64)]) -> Result<Vec<f64>, String> {
    if mix.is_empty() {
        return Err("risk mix is empty".to_string());
    }
    let mut lines = vec![0.0; spec.n_assets];
    lines[spec.liquidity] = spec.cash_buffer;
    let mut invested = vec![0.0; spec.n_assets];
    invested[mix[0].0] = spec.initial_capital - spec.cash_buffer;
    rebalance(&mut invested, mix)?;
    for index in 0..spec.n_assets {
        lines[index] += invested[index];
    }
    Ok(lines)
}

/// Simple return as a decimal. A sleeve cannot fall through zero, so the
/// annual draw is floored at -100%.
fn floor_simple_return(r: f64) -> f64 {
    r.max(-1.0)
}

fn grow_sleeve(balance: f64, r: f64) -> f64 {
    balance * (1.0 + r).max(0.0)
}

/// Asset returns for one year, and the inflation rate recorded this year.
/// With no inflation block this draws exactly `n_assets` normals, as before.
fn draw_year(
    spec: &Spec,
    year: usize,
    rng: &mut PyRandom,
    infl_rng: &mut PyRandom,
    prev_pi: f64,
) -> (Vec<f64>, f64) {
    let n = spec.n_assets;
    let mut z = vec![0.0; n];
    for shock in &mut z {
        *shock = rng.gauss(0.0, 1.0);
    }
    let z_inf = spec
        .inflation
        .as_ref()
        .filter(|block| block.sigma > 0.0)
        .map(|_| infl_rng.gauss(0.0, 1.0));
    let mut returns = vec![0.0; n];
    for asset in 0..n {
        let correlated = if let Some(block) = spec.inflation.as_ref().filter(|block| block.correlated)
        {
            joint_factor(&block.joint, asset + 1, &z, z_inf.expect("inflation shock"))
        } else {
            let mut correlated = 0.0;
            for (source, shock) in z.iter().enumerate() {
                correlated += spec.cholesky[asset][source] * shock;
            }
            correlated
        };
        let shock_scale = spec.sigma[asset][year];
        returns[asset] = floor_simple_return(if shock_scale == 0.0 {
            spec.mu[asset][year] / 100.0
        } else {
            (spec.mu[asset][year] + shock_scale * correlated) / 100.0
        });
    }
    let pi = match spec.inflation.as_ref() {
        None => prev_pi,
        Some(block) if block.sigma == 0.0 => block.mu,
        Some(block) => {
            let innov = if block.correlated {
                joint_factor(&block.joint, 0, &z, z_inf.expect("inflation shock"))
            } else {
                z_inf.expect("inflation shock")
            };
            (block.mu + block.phi * (prev_pi - block.mu) + block.sigma_eps * innov).max(-100.0)
        }
    };
    (returns, pi)
}

/// One projection's yearly asset returns and inflation path.
fn draw_projection_returns(spec: &Spec, projection: usize) -> (Vec<Vec<f64>>, Vec<f64>) {
    let id = spec.start_projection + projection + 1;
    let seed = mix_seed(spec.rng_seed, STREAM_RETURNS, id as u64);
    let mut rng = PyRandom::seed_u64(seed);
    let infl_seed = mix_seed(spec.rng_seed, STREAM_INFLATION, id as u64);
    let mut infl_rng = PyRandom::seed_u64(infl_seed);
    let mut years = Vec::with_capacity(spec.n_years);
    let mut pi = Vec::with_capacity(spec.n_years);
    let mut prev = spec.inflation.as_ref().map(|block| block.mu).unwrap_or(0.0);
    for year in 0..spec.n_years {
        let (returns, next_pi) = draw_year(spec, year, &mut rng, &mut infl_rng, prev);
        prev = next_pi;
        years.push(returns);
        pi.push(next_pi);
    }
    (years, pi)
}

/// One year of portfolio math, no CSV. `flow` is spec flow plus overlay.
/// `wealth_rate` is a fraction of the opening value, applied before flows.
fn advance_year(
    spec: &Spec,
    lines: &mut [f64],
    _period: usize,
    flow: f64,
    wealth_rate: f64,
    returns: &[f64],
    rebalance_mix: &[(usize, f64)],
) -> Result<f64, String> {
    let flow = apply_wealth(flow, total(lines), wealth_rate);
    let contributions = flow.max(0.0);
    let withdrawals = (-flow).max(0.0);
    let mut bop = lines.to_vec();
    bop[spec.liquidity] += contributions;
    let available_cash = bop[spec.liquidity];
    let cash_depletion = withdrawals.min(available_cash);
    let shortfall = withdrawals - cash_depletion;
    let mut ptf1 = bop;
    ptf1[spec.liquidity] -= cash_depletion;
    ptf1[spec.shortfall] -= shortfall;
    let mut ptf2 = ptf1;
    rebalance(&mut ptf2, rebalance_mix)?;
    let value_before_returns = total(&ptf2);
    let mut ptf3 = ptf2;
    for asset in 0..spec.n_assets {
        ptf3[asset] = grow_sleeve(ptf3[asset], returns[asset]);
    }
    let gain = total(&ptf3) - value_before_returns;
    let ptf5 = if gain >= 0.0 {
        let replenishment = (spec.cash_buffer - ptf3[spec.liquidity]).min(gain);
        let mut ptf4 = ptf3;
        ptf4[spec.liquidity] += replenishment;
        ptf4[spec.replenishment] -= replenishment;
        let mut ptf5 = ptf4;
        rebalance(&mut ptf5, rebalance_mix)?;
        ptf5
    } else {
        ptf3
    };
    let end_value = total(&ptf5);
    lines.copy_from_slice(&ptf5);
    Ok(end_value)
}

struct Candidate {
    mix: Vec<(usize, f64)>,
    rebalance_mix: Vec<(usize, f64)>,
    overlay: Vec<f64>,
}

fn parse_candidates(data: &[u8], spec: &Spec) -> Result<Vec<Candidate>, String> {
    let mut reader = Reader::new(data);
    let n = reader.u32()? as usize;
    if n == 0 {
        return Err("at least one candidate is required".to_string());
    }
    if n > 4096 {
        return Err("too many candidates".to_string());
    }
    let rebalance_ids: HashSet<usize> = spec.rebalance_mix.iter().map(|(index, _)| *index).collect();
    let mut candidates = Vec::with_capacity(n);
    for _ in 0..n {
        let n_mix = reader.u32()? as usize;
        let (mix, rebalance_mix) = if n_mix == 0 {
            (spec.mix.clone(), spec.rebalance_mix.clone())
        } else {
            if n_mix > spec.n_assets {
                return Err("candidate mix is too long".to_string());
            }
            let mut mix = Vec::with_capacity(n_mix);
            for _ in 0..n_mix {
                let index = checked_index(reader.u32()?, spec.n_assets, "candidate mix")?;
                let weight = reader.f64()?;
                mix.push((index, weight));
            }
            let rebalance_mix = mix
                .iter()
                .filter(|(index, _)| rebalance_ids.contains(index))
                .cloned()
                .collect();
            (mix, rebalance_mix)
        };
        let mut overlay = Vec::with_capacity(spec.n_years);
        for _ in 0..spec.n_years {
            overlay.push(reader.f64()?);
        }
        candidates.push(Candidate {
            mix,
            rebalance_mix,
            overlay,
        });
    }
    if reader.at != reader.data.len() {
        return Err("candidates have trailing bytes".to_string());
    }
    Ok(candidates)
}

/// Score many mixes and/or flow overlays on one shared return draw.
/// Returns `n_candidates * n_projections` ending NAVs, candidate-major.
pub fn run_packed_candidates(spec_data: &[u8], candidate_data: &[u8]) -> Result<Vec<f64>, String> {
    let spec = parse_spec(spec_data)?;
    let candidates = parse_candidates(candidate_data, &spec)?;
    if spec.tax.is_some() {
        return run_tax_candidates(&spec, &candidates);
    }
    let n_cand = candidates.len();
    let mut endings = vec![0.0; n_cand * spec.n_projections];
    for projection in 0..spec.n_projections {
        let (yearly, pi) = draw_projection_returns(&spec, projection);
        let base_flows = flows_for(&spec, projection);
        for (which, candidate) in candidates.iter().enumerate() {
            let mut lines = starting_portfolio_with(&spec, &candidate.mix)?;
            let mut end = 0.0;
            for period in 1..=spec.n_years {
                let year = period - 1;
                let flow = base_flows[year]
                    + indexed_cash(&spec, projection, year, &pi[..year])
                    + candidate.overlay[year];
                end = advance_year(
                    &spec,
                    &mut lines,
                    period,
                    flow,
                    wealth_rate_for(&spec, projection, year),
                    &yearly[year],
                    &candidate.rebalance_mix,
                )?;
            }
            endings[which * spec.n_projections + projection] = end;
        }
    }
    Ok(endings)
}

// Get the flows for the given projection.
fn flows_for<'a>(spec: &'a Spec, projection: usize) -> &'a [f64] {
    if spec.per_projection_flows {
        let start = projection * spec.n_years;
        &spec.flows[start..start + spec.n_years]
    } else {
        &spec.flows
    }
}

// Outputs to be written to the CSV and audit files.
struct Outputs {
    names: Vec<String>,
    csv: Option<BufWriter<File>>,
    audit: Option<BufWriter<File>>,
}

// Format a number like Python does.
fn py_num(value: f64) -> String {
    let text = format!("{value}");
    if text.contains('.') || text.contains('e') || text.contains('E') {
        text
    } else {
        format!("{text}.0")
    }
}

// Write a line to the CSV file.
fn write_csv_line(
    csv: &mut BufWriter<File>,
    id: usize,
    period: usize,
    variable: &str,
    risk: &str,
    value: f64,
) -> Result<(), String> {
    writeln!(csv, "{id},{period},{variable},{risk},{}", py_num(value)).map_err(|err| err.to_string())
}

// Write a portfolio to the CSV file.
fn write_portfolio(
    csv: &mut BufWriter<File>,
    id: usize,
    period: usize,
    variable: &str,
    names: &[String],
    lines: &[f64],
) -> Result<(), String> {
    for (asset, value) in lines.iter().enumerate() {
        write_csv_line(csv, id, period, variable, &names[asset], *value)?;
    }
    Ok(())
}

// Write a portfolio to the audit file.
fn write_audit_portfolio(
    audit: &mut BufWriter<File>,
    id: usize,
    period: usize,
    names: &[String],
    lines: &[f64],
) -> Result<(), String> {
    writeln!(
        audit,
        "simulation {id} period {period} total {}",
        py_num(total(lines))
    )
    .map_err(|err| err.to_string())?;
    for (asset, value) in lines.iter().enumerate() {
        writeln!(audit, "  {} {}", names[asset], py_num(*value)).map_err(|err| err.to_string())?;
    }
    Ok(())
}

fn run_tax_candidates(spec: &Spec, candidates: &[Candidate]) -> Result<Vec<f64>, String> {
    let tax = spec.tax.as_ref().expect("tax spec");
    let n_cand = candidates.len();
    let mut endings = vec![0.0; n_cand * spec.n_projections];
    for projection in 0..spec.n_projections {
        let (yearly, pi) = draw_projection_returns(spec, projection);
        let base_flows = flows_for(spec, projection);
        for (which, candidate) in candidates.iter().enumerate() {
            let start = starting_portfolio_with(spec, &candidate.mix)?;
            let mut books = tax::TaxBooks::open(
                &start,
                &candidate.rebalance_mix,
                tax,
                spec.liquidity,
                spec.shortfall,
                spec.replenishment,
            );
            let mut end = 0.0;
            for period in 1..=spec.n_years {
                let year = period - 1;
                let dollar = base_flows[year] + indexed_cash(spec, projection, year, &pi[..year]);
                let flow = apply_wealth(dollar, books.total(), wealth_rate_for(spec, projection, year));
                let snap = books.advance(flow, &yearly[year])?;
                end = total(&snap.ptf5);
            }
            endings[which * spec.n_projections + projection] = end;
        }
    }
    Ok(endings)
}

fn run_tax_projection(
    spec: &Spec,
    projection: usize,
    outputs: &mut Outputs,
) -> Result<Vec<f64>, String> {
    let tax = spec.tax.as_ref().expect("tax spec");
    let id = spec.start_projection + projection + 1;
    let names = outputs.names.clone();
    let seed = mix_seed(spec.rng_seed, STREAM_RETURNS, id as u64);
    let mut rng = PyRandom::seed_u64(seed);
    let infl_seed = mix_seed(spec.rng_seed, STREAM_INFLATION, id as u64);
    let mut infl_rng = PyRandom::seed_u64(infl_seed);
    let mut prev_pi = spec.inflation.as_ref().map(|block| block.mu).unwrap_or(0.0);
    let mut pi_hist: Vec<f64> = Vec::with_capacity(spec.n_years);
    let start = starting_portfolio(spec)?;
    let mut books = tax::TaxBooks::open(
        &start,
        &spec.rebalance_mix,
        tax,
        spec.liquidity,
        spec.shortfall,
        spec.replenishment,
    );
    if let Some(audit) = outputs.audit.as_mut() {
        write_audit_portfolio(audit, id, 0, &names, &start)?;
    }
    let flows = flows_for(spec, projection);
    let n = spec.n_assets;
    let mut nav = Vec::with_capacity(spec.n_years);
    let record = outputs.csv.is_some();

    for period in 1..=spec.n_years {
        let dollar = flows[period - 1] + indexed_cash(spec, projection, period - 1, &pi_hist);
        let flow = apply_wealth(dollar, books.total(), wealth_rate_for(spec, projection, period - 1));
        let year = period - 1;
        let (returns, next_pi) = draw_year(spec, year, &mut rng, &mut infl_rng, prev_pi);
        prev_pi = next_pi;
        pi_hist.push(next_pi);
        let snap = books.advance(flow, &returns)?;
        let end_value = total(&snap.ptf5);
        nav.push(end_value);

        if record {
            let csv = outputs.csv.as_mut().expect("csv writer");
            write_portfolio(csv, id, period, "ptf_bop", &names, &snap.bop)?;
            write_portfolio(csv, id, period, "ptf_eop", &names, &snap.ptf5)?;
            write_portfolio(csv, id, period, "ptf1", &names, &snap.ptf1)?;
            write_portfolio(csv, id, period, "ptf2", &names, &snap.ptf2)?;
            write_portfolio(csv, id, period, "ptf3", &names, &snap.ptf3)?;
            write_portfolio(csv, id, period, "ptf4", &names, &snap.ptf4)?;
            write_portfolio(csv, id, period, "ptf5", &names, &snap.ptf5)?;
            for asset in 0..n {
                write_csv_line(csv, id, period, "returns", &names[asset], returns[asset])?;
            }
            let scalars = [
                ("contributions", snap.contributions),
                ("withdrawals", snap.withdrawals),
                ("availableCash", snap.available_after),
                ("cashBuffer", spec.cash_buffer),
                ("cashDepletion", snap.cash_depletion),
                ("shortfall", snap.shortfall),
                ("cashReplenishment", snap.cash_replenishment),
                ("financialGainLoss", snap.gain),
                ("tax", snap.tax),
                ("yieldTax", snap.yield_tax),
                ("rebalanceTax", snap.rebalance_tax),
                ("incomeTax", snap.ordinary_tax),
                ("yieldBase", snap.yield_base),
                ("incomeBase", snap.ordinary_base),
                ("gainBase", snap.gain_base),
                ("taxBasis", snap.tax_basis),
                ("taxableValue", snap.segment_value[tax::TaxSegment::Taxable as usize]),
                (
                    "deferredValue",
                    snap.segment_value[tax::TaxSegment::TaxDeferred as usize],
                ),
                ("freeValue", snap.segment_value[tax::TaxSegment::TaxFree as usize]),
            ];
            for (variable, value) in scalars {
                write_csv_line(csv, id, period, variable, "", value)?;
            }
            for asset in 0..n {
                let income = snap.yield_income.get(asset).copied().unwrap_or(0.0);
                if income.abs() <= 1e-9 {
                    continue;
                }
                let amount = snap.yield_amount.get(asset).copied().unwrap_or(0.0);
                write_csv_line(csv, id, period, "yieldAmount", &names[asset], amount)?;
                write_csv_line(csv, id, period, "yieldIncome", &names[asset], income)?;
            }
        }
        if let Some(audit) = outputs.audit.as_mut() {
            write_audit_portfolio(audit, id, period, &names, &snap.ptf5)?;
        }
    }
    Ok(nav)
}

// Run a single projection.
fn run_projection(
    spec: &Spec,
    projection: usize,
    outputs: &mut Outputs,
) -> Result<Vec<f64>, String> {
    if spec.tax.is_some() {
        return run_tax_projection(spec, projection, outputs);
    }
    let id = spec.start_projection + projection + 1;
    let names = outputs.names.clone();
    let seed = mix_seed(spec.rng_seed, STREAM_RETURNS, id as u64);
    let mut rng = PyRandom::seed_u64(seed);
    let infl_seed = mix_seed(spec.rng_seed, STREAM_INFLATION, id as u64);
    let mut infl_rng = PyRandom::seed_u64(infl_seed);
    let mut prev_pi = spec.inflation.as_ref().map(|block| block.mu).unwrap_or(0.0);
    let mut pi_hist: Vec<f64> = Vec::with_capacity(spec.n_years);
    let mut lines = starting_portfolio(spec)?;
    if let Some(audit) = outputs.audit.as_mut() {
        write_audit_portfolio(audit, id, 0, &names, &lines)?;
    }
    let flows = flows_for(spec, projection);
    let n = spec.n_assets;
    let mut nav = Vec::with_capacity(spec.n_years);
    let record = outputs.csv.is_some();

    // Iterate over each year of the projection.
    for period in 1..=spec.n_years {
        let dollar = flows[period - 1] + indexed_cash(spec, projection, period - 1, &pi_hist);
        let flow = apply_wealth(dollar, total(&lines), wealth_rate_for(spec, projection, period - 1));
        let contributions = flow.max(0.0);
        let withdrawals = (-flow).max(0.0);
        let mut bop = lines.clone();
        bop[spec.liquidity] += contributions;
        let available_cash = bop[spec.liquidity];
        let cash_depletion = withdrawals.min(available_cash);
        let available_after = available_cash - cash_depletion;
        let shortfall = withdrawals - cash_depletion;
        let mut ptf1 = bop.clone();
        ptf1[spec.liquidity] -= cash_depletion;
        ptf1[spec.shortfall] -= shortfall;
        let mut ptf2 = ptf1.clone();
        rebalance(&mut ptf2, &spec.rebalance_mix)?;
        let value_before_returns = total(&ptf2);

        let year = period - 1;
        let (returns, next_pi) = draw_year(spec, year, &mut rng, &mut infl_rng, prev_pi);
        prev_pi = next_pi;
        pi_hist.push(next_pi);
        let mut ptf3 = ptf2.clone();
        for asset in 0..n {
            ptf3[asset] = grow_sleeve(ptf3[asset], returns[asset]);
        }
        let gain = total(&ptf3) - value_before_returns;
        let (ptf4, ptf5, cash_replenishment) = if gain >= 0.0 {
            let replenishment = (spec.cash_buffer - ptf3[spec.liquidity]).min(gain);
            let mut ptf4 = ptf3.clone();
            ptf4[spec.liquidity] += replenishment;
            ptf4[spec.replenishment] -= replenishment;
            let mut ptf5 = ptf4.clone();
            rebalance(&mut ptf5, &spec.rebalance_mix)?;
            (ptf4, ptf5, replenishment)
        } else {
            (ptf3.clone(), ptf3.clone(), 0.0)
        };
        let end_value = total(&ptf5);
        nav.push(end_value);

        if record {
            let csv = outputs.csv.as_mut().expect("csv writer");
            write_portfolio(csv, id, period, "ptf_bop", &names, &bop)?;
            write_portfolio(csv, id, period, "ptf_eop", &names, &ptf5)?;
            write_portfolio(csv, id, period, "ptf1", &names, &ptf1)?;
            write_portfolio(csv, id, period, "ptf2", &names, &ptf2)?;
            write_portfolio(csv, id, period, "ptf3", &names, &ptf3)?;
            write_portfolio(csv, id, period, "ptf4", &names, &ptf4)?;
            write_portfolio(csv, id, period, "ptf5", &names, &ptf5)?;
            for asset in 0..n {
                write_csv_line(csv, id, period, "returns", &names[asset], returns[asset])?;
            }
            let scalars = [
                ("contributions", contributions),
                ("withdrawals", withdrawals),
                ("availableCash", available_after),
                ("cashBuffer", spec.cash_buffer),
                ("cashDepletion", cash_depletion),
                ("shortfall", shortfall),
                ("cashReplenishment", cash_replenishment),
                ("financialGainLoss", gain),
            ];
            for (variable, value) in scalars {
                write_csv_line(csv, id, period, variable, "", value)?;
            }
        }
        if let Some(audit) = outputs.audit.as_mut() {
            write_audit_portfolio(audit, id, period, &names, &ptf5)?;
        }
        lines = ptf5;
    }
    Ok(nav)
}

// Open an output file.
fn open_output(path: &str, append: bool) -> Result<BufWriter<File>, String> {
    let file = if append {
        OpenOptions::new().create(true).append(true).open(path)
    } else {
        File::create(path)
    }
    .map_err(|err| format!("cannot write {path}: {err}"))?;
    Ok(BufWriter::new(file))
}

// Run the engine.
pub fn run_packed(data: &[u8]) -> Result<Vec<f64>, String> {
    run_packed_with_progress(data, None, std::ptr::null_mut())
}

/// Same as `run_packed`, and calls `progress(done, total, user)` after each
/// projection in this call (`done` is 1-based within the slice).
pub fn run_packed_with_progress(
    data: &[u8],
    progress: Option<unsafe extern "C" fn(u32, u32, *mut c_void)>,
    progress_user: *mut c_void,
) -> Result<Vec<f64>, String> {
    let spec = parse_spec(data)?;
    let mut outputs = Outputs {
        names: spec.names.clone(),
        csv: match &spec.csv_path {
            Some(path) => {
                let mut csv = open_output(path, spec.append_outputs)?;
                if !spec.append_outputs {
                    writeln!(csv, "simulation,period,variable,risk,value")
                        .map_err(|err| err.to_string())?;
                }
                Some(csv)
            }
            None => None,
        },
        audit: match &spec.audit_path {
            Some(path) => {
                let mut audit = open_output(path, spec.append_outputs)?;
                if !spec.append_outputs {
                    writeln!(
                        audit,
                        "rng_seed={} projections={} years={}",
                        spec.rng_seed, spec.n_projections, spec.n_years
                    )
                    .map_err(|err| err.to_string())?;
                }
                Some(audit)
            }
            None => None,
        },
    };
    let mut nav = Vec::with_capacity(spec.n_projections * spec.n_years);
    let total = spec.n_projections as u32;
    for projection in 0..spec.n_projections {
        nav.extend(run_projection(&spec, projection, &mut outputs)?);
        if let Some(callback) = progress {
            unsafe {
                callback((projection as u32) + 1, total, progress_user);
            }
        }
    }
    if let Some(csv) = outputs.csv.as_mut() {
        csv.flush().map_err(|err| err.to_string())?;
    }
    if let Some(audit) = outputs.audit.as_mut() {
        audit.flush().map_err(|err| err.to_string())?;
    }
    Ok(nav)
}

#[cfg(test)]
mod tests {
    use super::{floor_simple_return, grow_sleeve, mix_seed};

    #[test]
    fn mix_seed_matches_python() {
        assert_eq!(mix_seed(1, 1, 1), 3706301126960965570);
    }

    #[test]
    fn simple_return_floors_at_minus_one() {
        assert_eq!(floor_simple_return(-1.10), -1.0);
        assert_eq!(floor_simple_return(-1.0), -1.0);
        assert_eq!(floor_simple_return(-0.4), -0.4);
        assert_eq!(floor_simple_return(0.2), 0.2);
        assert_eq!(grow_sleeve(100_000.0, -1.10), 0.0);
        assert_eq!(grow_sleeve(100_000.0, -0.5), 50_000.0);
        assert!((grow_sleeve(100_000.0, 0.1) - 110_000.0).abs() < 1e-9);
    }
}
