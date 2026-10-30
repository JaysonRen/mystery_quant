"""Equal frozen slots; unused cash is never reassigned."""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal

import pandas as pd

from mystery_quant.strategies.adaptive_short import cash_flow


@dataclass(frozen=True)
class LowVolIntent:
    event_id: str
    signal_date: date
    ts_code: str
    variant: str
    cost_bp: int
    rank: int
    limit_cents: int
    quantity: int


def freeze_intents(quality: pd.DataFrame) -> list[LowVolIntent]:
    """Use T prices and fee schedule only; cost scenarios share the frozen lots."""
    result = []
    for variant in ("low_vol", "liquidity"):
        selected = quality.loc[quality[variant + "_rank"].le(20)].sort_values(variant + "_rank")
        for row in selected.to_dict("records"):
            day, code = row["signal_date"], row["ts_code"]
            limit = int((Decimal(str(row["close"])) * 101).to_integral_value(rounding=ROUND_FLOOR))
            quantity = 500_000 // (limit * 100) * 100
            while quantity and cash_flow(limit, quantity, "buy", day)[0] > 500_000:
                quantity -= 100
            for bp in (10, 25):
                result.append(
                    LowVolIntent(
                        f"{day}:{variant}:{code}:{bp}",
                        day,
                        code,
                        variant,
                        bp,
                        int(row[variant + "_rank"]),
                        limit,
                        quantity,
                    )
                )
    return result
