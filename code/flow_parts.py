"""Write the named parts of each path's external flows.

Stdlib only. The Rust engine still receives one net per year. This file keeps
the names that were added together to make that net.
"""

from __future__ import annotations

from pathlib import Path


def ordered_names(audit: dict[str, list[float]]) -> list[str]:
    preferred = ("contributions", "withdrawals")
    names = [name for name in preferred if name in audit]
    names.extend(name for name in audit if name not in names)
    return names


def flat_audit(
    years: int,
    contribution: float,
    contribution_from: int,
    contribution_to: int,
    withdrawal: float,
    withdrawal_from: int,
    withdrawal_to: int,
) -> dict[str, list[float]]:
    """One schedule shared by every path. Withdrawals are stored as negative amounts."""
    contributions = [0.0] * years
    withdrawals = [0.0] * years
    if contribution > 0:
        for year in range(contribution_from, contribution_to + 1):
            if 1 <= year <= years:
                contributions[year - 1] += contribution
    if withdrawal > 0:
        for year in range(withdrawal_from, withdrawal_to + 1):
            if 1 <= year <= years:
                withdrawals[year - 1] -= withdrawal
    return {"contributions": contributions, "withdrawals": withdrawals}


def _field(name: str) -> str:
    if any(ch in name for ch in ",\"\r\n"):
        return '"' + name.replace('"', '""') + '"'
    return name


def _amount(value: float) -> str:
    text = format(float(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


class FlowPartsWriter:
    """Append one path at a time so the names do not stay in memory."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("w", encoding="utf-8", newline="\n")
        self._file.write("simulation,period,name,basis,value\n")

    def add(
        self,
        simulation: int,
        audit: dict[str, list[float]],
        wealth: dict[str, list[float]] | None = None,
    ) -> None:
        for name in ordered_names(audit):
            for period, value in enumerate(audit[name], start=1):
                if value == 0:
                    continue
                self._file.write(f"{simulation},{period},{_field(name)},cash,{_amount(value)}\n")
        for name, rates in (wealth or {}).items():
            for period, value in enumerate(rates, start=1):
                if value == 0:
                    continue
                self._file.write(f"{simulation},{period},{_field(name)},wealth,{_amount(value)}\n")

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> "FlowPartsWriter":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
