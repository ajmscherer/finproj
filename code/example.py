"""Short example: run finproj as a library and print the horizon NAV."""

from pathlib import Path

from inv_proj import cv
from inv_proj_runner import (
    default_config,
    rate_below,
    run_simulation,
    success_rate,
)

from tax_books import TaxInput

def main() -> None:
    config = default_config()
    config.initial_capital = "1M"
   
    config.cash_buffer = "0"
    config.withdrawals = "0"
    config.max_year = 10
    config.nb_projections = 100
    config.rng_seed = 1
    config.risk_mix = {
        "bonds": 0,
        "stocks": 50,
        "real_estate": 0,
        "pmetal": 0,
        "crypto": 0,
        "money_market": 50,
    }

    config.tax =TaxInput(
        ordinary=0.20, 
        gains=0.20, 
        yields={"bonds": 0.01, "stocks": 0.02, "real_estate": 0.03, "pmetal": 0.04, "crypto": 0.05, "money_market": 0.06},
        shares={"stocks": (0.5, 0.5, 0.5), "bonds": (0.5, 0.5, 0.5), "real_estate": (0.5, 0.5, 0.5), "pmetal": (0.5, 0.5, 0.5), "crypto": (0.5, 0.5, 0.5), "money_market": (0.5, 0.5, 0.5)}
        )
    
    config.viva_source = (

        "life: Alex, man, born 1966\n"
        "event: sale, year 2034, probability 10%\n"
        "flow: proceeds, -400k, upon sale\n"
#        "flow: pension, 25k per year, from year 2031, until Alex's death\n"
    )

    config.output_dir = Path(__file__).resolve().parent.parent / "output" / "example"

    print(
        f"\n\n\n{config.nb_projections} projections over {config.max_year} years"
    )
    print(config.viva_source.strip())
    print("\n\n")


    result = run_simulation(config, engine_preference="Python")

    nav = result.nav_observers[f"Net Asset Value @ year {config.max_year:>2}"]
    start = cv(config.initial_capital)
    print(f"mean    {nav.mean():>14,.0f}")
    print(f"p10     {nav.quantile(0.10):>14,.0f}")
    print(f"median  {nav.quantile(0.50):>14,.0f}")
    print(f"p90     {nav.quantile(0.90):>14,.0f}")
    print(f"above {start:,.0f}: {success_rate(nav, start):.0f}%")
    print(f"below zero: {rate_below(nav):.0f}%")
    print(result.output_csv)

    print("\n\n")

if __name__ == "__main__":
    main()
