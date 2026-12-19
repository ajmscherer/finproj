# finproj

## Stochastic financial projections to optimize asset management

- A simple Monte Carlo simulation tool that projects future investment portfolio performance under various assumptions: portfolio composition, asset returns, and withdrawal needs.
- It helps users evaluate different asset allocation strategies, and safety cash levels, under various market scenarios to make better-informed asset allocation and fund withdrawal decisions.
- It runs locally on your machine and is accessible via a user-friendly browser interface, guaranteeing the privacy and confidentiality of the data used in your simulations.

<div align="center">
<img src="screenshots/bandeau_image.jpeg" alt="Illustration of a couple walking on a beach" height="200" style="border:0; outline:0; vertical-align:middle;">
<img src="screenshots/screen_recording1.gif" alt="finproj GUI demo animation" height="200" style="border:0; outline:0; vertical-align:middle;">
<br><br>
<a href="https://buymeacoffee.com/xquucceazk"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="60"></a>
</div>


## Features

- Stochastic modeling using Monte Carlo simulation
- **Local web GUI** for editing assumptions, running simulations, and viewing live-updating charts and summary statistics (the program can also run from the command line and be used as a library in other application, subject to licensing)
- Flexible input assumptions: expected returns, volatility, initial capital, contributions and withdrawals (with optional period ranges), cash buffer, horizon, and projection count
- **Customizable asset classes** — rename, add, or remove optional investable assets; four core classes are always present (Cash, Money Market, Bonds, Stocks)
- **Customizable flows through [Viva](https://github.com/ajmscherer/viva) integration** — user can define their own flows in the **Additional flows** editor, validate syntax, and save programs in assumptions JSON
- **Optional inflation for indexed cash flows** — a repeating flow can say `with inflation`. The engine grows that payment from its written amount. Asset averages are used as stored. `rising 2% per year` is applied by Viva before the run. Library runs set this on `SimulationConfig`
- **Save and load assumptions** as JSON files from the GUI sidebar
- Correlated asset-class returns via Cholesky decomposition of a user-defined correlation matrix
- Generates thousands of projections (default: 2,000 projections over 15 years)
- **Interactive results**: NAV fan chart (median with nested probability-density bands), horizon-year NAV distribution histogram, and key outcome probabilities
- Companion Excel workbook (`output/finproj.xlsx`) for deeper analysis (scenario navigator, additional charts)
- Runs entirely on your local machine — no cloud services or third-party APIs; suitable for sensitive financial data

## Quick Start

The first thing to do is to download the program from the GitHub repository and install the required dependencies. If you are not familiar with GitHub, you may want to ask your favorite AI assistant to guide you with this. Here is a prompt that you can use:
```
I'm non-technical. Please help me install and run finproj (https://github.com/ajmscherer/finproj) on [Windows/Mac/Linux]. One step at a time. Phases: (1) explain requirements shortly, in plain English, (2) diagnose my PC for Python 3. rust, 10+, gh, disk, port 8501, (3) install only what's missing using official sources, (4) clone with `gh repo clone ajmscherer/finproj`, (5) run run_gui.bat or ./run_gui.sh and open http://localhost:8501. Use the project's .venv launcher — don't make me install Streamlit globally unless troubleshooting. Wait for my output after each step. Assume I don't have a GitHub account.
```

You then have the option to run the program from the command line or from a web browser (graphic user interface).

```bash
cargo build --release --manifest-path rust/Cargo.toml -p finproj_engine
```

That build is optional. When the Rust library is missing, the simulation runs in Python instead. Step 4 of the GUI says which engine is available and which one is running.

### 1. Run the programme from the command line (no graphic user interface)

Python 3.8 or higher is required to run the program from the command line.

The simplest way to start the simulation is to use the launcher scripts from the project root:

- **Mac / Linux:** `./run_simulation.sh`
- **Windows:** double-click `run_simulation.bat`, or run it from Command Prompt

These scripts activate the local `.venv` if present, then run the simulation for you.

Alternatively, from the project root:

```bash
python code/inv_proj_run.py
```

Either approach will generate or update `output/output.csv` with the simulation results. See how to visualize the results in Excel below.

### 2. Run as a web application (graphic user interface)

Python 3.10 or higher is required. From the project root (after cloning or downloading the repository), launch the local app:

- **Mac / Linux:** `./run_gui.sh`
- **Windows:** double-click `run_gui.bat`, or run it from Command Prompt

On the first run, the launcher creates a `.venv` folder in the project and installs dependencies from `requirements.txt` (this avoids system-wide `pip`, which modern Linux distributions often block).

On Debian or Ubuntu, if virtual-environment creation fails, install: `sudo apt install python3-venv python3-full`, then run the launcher again.

The GUI runs on `localhost` only. The main workflow has these sections:

1. **Contributions, withdrawals, and additional flows** — annual contributions and withdrawals (each with **From period** / **To period**), plus the optional **Additional flows** Viva editor
2. **Portfolio** — initial capital and cash buffer; customize the asset list (rename, add optional classes, remove optional classes), set weights, and load preset mixes
3. **Assets performance and volatility** — expected return (μ) and volatility (σ) per asset, plus pairwise correlations
4. **Simulation** — simulation description, horizon, and projection count; then run or refresh the simulation. The **Run simulation** button is at the bottom of this section. The progress bar and charts refresh about eight times during the run, then show:
   - NAV fan chart (P10 / median / P90 with nested probability-density bands)
   - NAV distribution at the horizon year
   - Probability of negative final NAV and probability of exceeding initial capital
   - Summary statistics table (mean, std dev, percentiles, min/max at years 1, 5, 10, and horizon)
   - Download link for `output.csv`

Use the sidebar to name, save, load, or export assumption sets as JSON, and to set the output directory.

For additional charts and the scenario navigator, refresh `output/finproj.xlsx` in Excel as described below.

### 4. Visualize Results in Excel

- Open `output/finproj.xlsx`
- Make sure the Excel file is properly connected to the `output/output.csv` file generated by the simulation:
  - in Excel, go to Data -> Get Data (Power Query) -> Launch Power Query Editor
  - locate the 'output' query and click on 'Advanced Editor'
  - in line 2, change the path to where `output/output.csv` is located on your drive
- Go to the Data tab → click Refresh All
- After running a new simulation, simply refresh the Excel file to see the latest Monte Carlo results seamlessly.

### 5. Change the Financial Assumptions

**GUI (recommended):** use the various sections in the GUI to change contributions and withdrawals (including period ranges) and optional Viva flows (section 1); set initial capital and cash buffer, rename/add/remove assets, and adjust allocation (section 2); change returns and correlations (section 3); and set description, horizon, and number of runs then run the simulation (section 4). Assumptions can be saved and reloaded from the sidebar.

**Command line / code:** defaults live in [code/inv_proj_runner.py](code/inv_proj_runner.py). [code/inv_proj_run.py](code/inv_proj_run.py) is a thin entry point that runs those defaults.

- Edit `SimulationConfig` defaults (or the `DEFAULT_*` constants) for capital, contributions, withdrawals, period ranges, cash buffer, horizon, projection count, and optional `viva_source`.
- Edit `default_asset_classes()` in [code/asset_classes.py](code/asset_classes.py) to change the built-in asset list programmatically.
- Edit `DEFAULT_RISK_MIX_PRESETS` for the `safe`, `moderate`, and `performance` allocation presets.
- Edit `DEFAULT_RISK_PARAM` for expected return (`mu`) and volatility (`sigma`) per asset id.
- Edit `DEFAULT_RISK_CORRELATION` for pairwise correlations between asset ids.
- Optional `inflation` on `SimulationConfig`: long-run rate `mu`, range `sigma`, persistence `phi` (from −1 to 1, excluding both ends), and correlations from an asset id to a number from −1 to 1. `contributions_with_inflation` and `withdrawals_with_inflation` mark the standard contribution and withdrawal. A flow in `viva_source` can say `with inflation`.

#### Asset classes

Every simulation uses an **asset catalog**. Four assets are always required and cannot be removed:


| Asset id       | Default name | Role                                                                                               |
| -------------- | ------------ | -------------------------------------------------------------------------------------------------- |
| `cash`         | Cash         | Liquidity buffer — holds the cash reserve; withdrawals are taken from here first                   |
| `money_market` | Money Market | Investable low-risk asset                                                                          |
| `bonds`        | Bonds        | Investable asset; also covers withdrawal shortfalls and funds cash-buffer replenishment from gains |
| `stocks`       | Stocks       | Investable equity asset                                                                            |


Optional defaults (Crypto, Precious Metals, Real Estate) can be renamed, removed, or supplemented with new investable classes. In the GUI, section 2 sets weights for **investable** assets only; Cash is configured separately as the liquidity buffer in section 2. Display names are user-editable; stable **asset ids** (e.g. `bonds`, `real_estate`) are used internally in CSV output and configuration dictionaries.

The amount parser accepts shorthand values such as `40k`, `1M`, and `2.5B`, so you can modify capital and withdrawal assumptions without converting everything to raw numbers first.

## Project Structure

- `code/inv_proj.py` — Core simulation logic and classes
- `code/asset_classes.py` — Asset catalog: required/optional classes, roles, add/rename/remove
- `code/assumptions.py` — Save/load scenario assumptions as JSON (used by the GUI)
- `code/inflation.py` — Inflation path, persistence, and scaling of indexed cash flows
- `code/viva_adapter.py` — `VivaFlowEngine` adapter: builds Viva engine, `draw_flows(seed)` → per-year net flows and audit by flow name. Flows marked `with inflation` stay as base amounts
- `code/viva_summary.py` — Parse and summarize Viva programs for the GUI (lives, events, flows)
- `code/inv_proj_runner.py` — Shared simulation configuration, Viva program composition, and runner (used by CLI and GUI)
- `code/inv_proj_run.py` — Command-line entry point
- `gui/v1/app.py` — Streamlit GUI: assumptions, runs, charts, and summary statistics
- `gui/v1/charts.py` — Matplotlib chart builders (NAV fan chart, distribution histogram)
- `gui/v1/formatting.py` — Compact number formatting and summary table HTML
- `gui/v1/theme.py` — Browser styling tokens (fonts, colors, spacing, borders); edit `THEME` to customize
- `.streamlit/config.toml` — Base Streamlit theme (primary color, backgrounds)
- `requirements.txt` — Python dependencies (Streamlit, matplotlib, Viva)
- `assumptions/` — Default location for saved scenario JSON files
- `screenshots/` — README illustration and example Excel output screenshots
- `output/finproj.xlsx` — Companion Excel workbook for visualization and analysis
- `output/output.csv` — Generated simulation results (created at runtime, not committed to Git)
- `output/audit.txt` — Simulation audit log (created at runtime)
- `tests/test_correlated_returns.py` — Statistical tests for correlated return sampling
- `tests/test_asset_classes.py` — Tests for the asset catalog
- `tests/test_assumptions.py` — Tests for assumptions save/load and config round-trip
- `tests/test_viva_flow_engine.py` — Tests for Viva flow engine and program summarization. A `country = Japan` life still becomes yearly amounts. A `smoking = smoker` life is refused before any amount is built.
- `tests/test_inflation.py` — Tests for the inflation path and indexed cash flows

## How It Works

`finproj` is a stochastic financial projection tool that uses **Monte Carlo simulation** to model how an investment portfolio might evolve over time under uncertain market conditions. Instead of giving a single "expected" outcome, it runs thousands of possible future scenarios to show a realistic range of results — helping users understand risks and make more informed asset allocation decisions.

The core engine lives in `code/inv_proj.py`. Investable assets are defined by an **asset catalog** (`code/asset_classes.py`) rather than a fixed hard-coded list. Each asset has a stable id, a display name, and one or more **roles** (liquidity buffer, investable, shortfall source, replenishment source). The engine models annual returns using normal distributions with user-defined expected returns (mu) and volatility (sigma). A `Portfolio` class manages allocation across investable assets, handles rebalancing, cash withdrawals, and the cash buffer.

Each Monte Carlo run (`Projection` class) starts with an initial capital, splits it between a **Cash** liquidity reserve and the invested portfolio, then simulates year by year. In every period the model:

- Applies the net cash flow for that year (contributions add to Cash; withdrawals are taken from Cash first, then Bonds if needed),
- Rebalances the portfolio to the target mix,
- Draws correlated random returns for each asset class,
- Applies those returns and optionally replenishes the cash buffer from gains (typically from Bonds).

Cash flows come from Viva: flat contributions and withdrawals from the config are compiled into a Viva program together with any **Additional flows** DSL. Each projection draws its own flow path (`draw_flows(seed=projection_id)`), so probabilistic life events can vary across runs while staying deterministic for a given seed.

Viva samples each death before it emits amounts. finproj keeps one net amount per year. It does not read the life, the mortality table, or the death year. A life with no table clause still uses the US SSA 2023 period table. `country = Japan` uses the Japanese period table bundled in Viva and still arrives here as yearly amounts. `country = Canada` uses the Canadian period table bundled in Viva and still arrives here as yearly amounts. `country = France`, the United Kingdom, Germany, Switzerland, Spain, Hong Kong, or Singapore uses that country's bundled period table and still arrives here as yearly amounts. `country = US` uses that same SSA table. `smoking = smoker` or `smoking = nonsmoker` asks Viva for an official 2017 CSO ultimate table. Those rates are not bundled, so building the engine raises instead of silently using the US table. A life can set only one of `mortality`, `country`, and `smoking`. The local virtualenv installs Viva editable from the Viva checkout, so a local run uses that checkout. `requirements.txt` still installs Viva from GitHub for a fresh install.

A flow marked `with inflation` keeps its written amount. Each projection draws an inflation path that starts at the long-run rate, carries a share of last year's gap when persistence is set, and adds a shock when the range is above zero. The rate can fall below zero and stops at −100%. In the series' first year the level is 1. Later years compound the path onto the base. Asset returns use the averages and ranges stored for each asset. A correlation with an asset can move that asset, scaled by the asset's own range. A range of zero leaves the asset on its average. The Rust engine reads this as an `FPR2` block. A study with no indexed flow and a fixed inflation rate stays on `FPR1`.

`code/inv_proj_runner.py` holds the default configuration; `code/inv_proj_run.py` runs it from the command line. Defaults use **2,000 projections** over **15 years** with a diversified "performance" mix (e.g., 40% Stocks, 30% Bonds, 20% Real Estate, plus smaller allocations to Crypto and Precious Metals). The projection loop runs in the Rust engine (`rust/engine`). It fills the NAV statistics and the fan chart, and it writes `output/output.csv` and `output/audit.txt`. Asset display names appear in the CSV; ids are used internally.

The generated `output/output.csv` serves as the bridge to the companion Excel file (`output/finproj.xlsx`). After running the simulation, users simply refresh the spreadsheet to see updated charts, summary statistics, and visualizations of the thousands of possible portfolio outcomes.

This approach gives a transparent, probabilistic view of long-term portfolio behavior rather than a single deterministic forecast.

## Analysis of the output

### 1. Structure of the output file

The output file contains all the values observed during the computation across all simulations, all periods, and all asset classes.
The following screenshot shows the structure of the `output/output.csv` generated by the simulation:

<div align="center">
<img src="screenshots/Screenshot 4.png" alt="Structure of output.csv" width="600">
</div>

Each row of `output/output.csv` has the following columns:

| Column | Description |
| ------ | ----------- |
| `simulation` | The id of the run to which the row belongs |
| `period` | The year (period) in which the value applies |
| `variable` | The observed quantity during the period (e.g. `ptf_bop` = portfolio NAV at beginning of period; `ptf_eop` = portfolio NAV at end of period; `withdrawals` = amount withdrawn during the period) |
| `risk` | The asset class (display name) to which the amount value corresponds |
| `value` | The numeric amount for that variable |

### 2. Companion visualization spreadsheet

The `output/finproj.xlsx` companion file contains the following visualizations, helpful for humans:

#### Moments of the simulations

<div align="center">
<img src="screenshots/Screenshot 3.jpg" alt="Moments of the simulations" width="800">
</div>

#### Evolution of the Net Asset Value (NAV)

<div align="center">
<img src="screenshots/Screenshot 1.jpg" alt="NAV evolution" width="800">
</div>

#### Scenario navigator

<div align="center">
<img src="screenshots/Screenshot 2.jpg" alt="Scenario navigator" width="800">
</div>

## For Those Who Want to Look Under the Hood

### Introduction

The simulation is built around a clean **Observer pattern**, which keeps the core engine decoupled from how results are collected and stored.

At the heart of the system is the `Projection` class. As it runs each Monte Carlo projection year by year, it notifies a list of registered **observers** after every period. This design makes it easy to add new types of analysis without modifying the simulation logic itself.

Currently, the main observers are:

- **`StatisticalObserver`**: Tracks Net Asset Value (NAV) at specific years (1, 5, 10, and the horizon by default). It calculates summary statistics (mean, std dev, percentiles, min/max) across all simulation projections.
- **`NavFanObserver`**: Collects end-of-year NAV for every year and projection, powering the GUI fan chart and horizon-year distribution histogram (including live updates during a run).
- **`CSV_Observer`**: Writes the full raw data from every simulation projection into `output/output.csv`. This detailed output powers the companion Excel visualizer.
- **`AuditObserver`**: Writes a textual audit log of the run to `output/audit.txt`.

This observer-based architecture makes the code highly extensible. If you want to add new metrics (such as maximum drawdown, probability of ruin, or inflation-adjusted spending), you can simply create a new observer class that implements the required interface and register it in `code/inv_proj_runner.py` — without touching the core simulation engine.

The entire model is intentionally transparent and modular, so advanced users can inspect, modify, or extend any part of the stochastic projection process.

### Main class diagram

```mermaid
classDiagram
    class AssetCatalog {
      +assets
      +liquidity_id()
      +shortfall_id()
      +investable_ids()
      +add(name)
      +rename(id, name)
      +remove(id)
    }

    class AssetClass {
      +id
      +name
      +required
      +roles
    }

    class ps {
      <<Enum>>
      START
      BOP
      EOP
      WRAPUP
    }

    class RV {
      <<abstract>>
      +draw()
    }

    class Norm {
      +mu
      +sigma
      +draw()
    }

    class Risk {
      +asset_id
      +name
      +distribution
      +buildRisks(risk_param, max_year)
    }

    class Portfolio {
      +lines
      +create(amount, composition)
      +create_liquidity_buffer(amount, liquidity_asset_id)
      +create_non_cash(amount, risk_mix)
      +dup()
      +applyReturns(returns)
      +growByPeriodMovement(movements)
      +rebalance(targetMix)
      +total_value()
      +getComposition()
    }

    class Observer {
      <<abstract>>
      +processNotification(observed, **params)
    }

    class Observable {
      +observers
      +registerObserver(observer)
      +notifyObservers(**params)
    }

    class Projection {
      +initial_capital
      +flows
      +cashBuffer
      +risk_mix
      +risk_distribution
      +asset_catalog
      +nb_years
      +nb_projections
      +run(id)
      +start(id)
      +processPeriod(period)
      +set_flows(flows)
      +wrapUp()
    }

    class StatisticalObserver {
      +values
      +mean()
      +std()
      +quantile(pct)
      +getDetails()
    }

    class NavFanObserver {
      +values_by_year
      +mean_curve()
      +std_curve()
      +quantile_curve(pct)
    }

    class AuditObserver {
      +out
      +processNotification(observed, **params)
    }

    class CSV_Observer {
      +file_name
      +lines
      +ptfs
      +vars
      +addHeader(observed)
      +write_data(observed)
      +save(observed)
    }

    RV <|-- Norm
    Observer <|-- StatisticalObserver
    Observer <|-- NavFanObserver
    Observer <|-- AuditObserver
    Observer <|-- CSV_Observer
    Observable <|-- Projection

    AssetCatalog o--> AssetClass : contains
    Risk --> RV : uses distributions
    Projection --> Portfolio : creates and updates
    Projection --> Risk : consumes distributions
    Projection --> AssetCatalog : uses asset roles
    Projection --> ps : emits lifecycle steps
    Observable o--> Observer : notifies
    Portfolio --> AssetClass : keyed by asset id
    StatisticalObserver --> Projection : observes
    NavFanObserver --> Projection : observes
    AuditObserver --> Projection : observes
    CSV_Observer --> Projection : observes
```



## License

**finproj** is dual-licensed:

- **Open Source**: [GNU AGPLv3](./LICENSE) — Free for open-source projects, personal use, research, and modifications (with source disclosure for network use).
- **Commercial License**: Available for businesses that want to use the software without AGPL obligations (closed-source integration, SaaS, etc.). See [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md).

For commercial licensing, pricing, or custom terms, please contact the author via **GitHub** ([open an Issue](https://github.com/ajmscherer/finproj/issues/new) or send a direct message).

## Editing credits

Alex Scherer developed **finproj** with editorial and technical assistance from several AI assistants, including Grok, Cursor, and others. Their contributions include this README—especially the sections analyzing how the code works, grammar and stylistic review, and setup instructions for the web GUI—as well as related launcher scripts.

## Disclaimer

This tool is presented "as is", for educational and informational purposes only. It is not financial advice. Always consult a qualified financial advisor for actual investment decisions.