"""Frozen inputs and evidence identity for the independent adaptive-short probe."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from mystery_quant.strategies.adaptive_short import INITIAL_CENTS as INITIAL_CENTS

YEARS = (2018, 2020, 2022, 2024)
CUTOFF = date(2026, 9, 10)

COSTS = (10, 25)
VARIANTS = ("strategy", "liquidity", "ungated")
SOURCE_FIELDS = {
    "raw.stock_daily": (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "pct_chg",
        "amount",
    ),
    "raw.stock_adj_factor": ("ts_code", "trade_date", "adj_factor"),
    "raw.stock_daily_basic": ("ts_code", "trade_date", "turnover_rate", "circ_mv"),
    "raw.stock_limit": ("ts_code", "trade_date", "up_limit", "down_limit"),
    "raw.stock_st": ("ts_code", "trade_date", "type"),
    "raw.stock_suspend": ("ts_code", "trade_date", "suspend_type", "suspend_timing"),
}
DOCS = (
    "docs/research/adaptive-short/v1/adaptive-short-v1-development.md",
    "docs/research/adaptive-short/v1/adaptive-short-v1-audit.md",
)
EQUITY_DOCS = (
    "docs/research/adaptive-short/v1/equity-input-development-20261014.md",
    "docs/research/adaptive-short/v1/equity-input-audit-20261014.md",
)


class AdaptiveIdentityError(ValueError):
    """A frozen input or completed artifact conflicts with this invocation."""


def digest(value: Any) -> str:
    """Hash finite canonical JSON without exposing configuration secrets."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def validate_id(value: str) -> None:
    """Reject path traversal before creating files or opening the database."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value):
        raise AdaptiveIdentityError("invalid adaptive-short research id")


@dataclass(frozen=True)
class EquityEvidence:
    """Explicit date/security evidence, never absence inferred from a partial register.

    Clear records are supplied by an independently evidenced input (or offline
    synthetic fixtures). The current seven-event historical register has no such
    records. It therefore cannot certify an otherwise unlisted holding window.
    """

    present: frozenset[tuple[date, str]] = frozenset()
    clear: frozenset[tuple[date, str]] = frozenset()
    identity: dict[str, Any] = field(default_factory=lambda: {"scope": "missing"})

    def status(self, day: date, code: str) -> str:
        """Return a close obligation status with real events taking precedence."""
        if (day, code) in self.present:
            return "present"
        return "clear" if (day, code) in self.clear else "unknown"

    def to_dict(self) -> dict[str, Any]:
        """Serialize all consumed facts so resumes cannot silently change scope."""
        return {
            "identity": self.identity,
            "present": [[day.isoformat(), code] for day, code in sorted(self.present)],
            "clear": [[day.isoformat(), code] for day, code in sorted(self.clear)],
        }


def load_registered_evidence(
    project_root: Path, equity_input: Path | None = None
) -> EquityEvidence:
    """Read the existing seven-event input without treating unlisted dates as clear."""
    if equity_input is not None:
        from mystery_quant.data.equity_evidence import read_equity_evidence
        from mystery_quant.data.exceptions import DataError

        legacy = load_registered_evidence(project_root)
        try:
            supplied = read_equity_evidence(equity_input)
        except DataError:
            raise AdaptiveIdentityError("equity input verification failed") from None
        present = frozenset((date.fromisoformat(day), code) for day, code in supplied["present"])
        return EquityEvidence(
            present=legacy.present | present,
            identity={
                "scope": "merged_partial_posthoc_events_not_absence_proof",
                "legacy": legacy.to_dict(),
                "input": supplied["identity"],
                "conflicts": supplied["audit"]["conflicts"],
                "cash_and_share_settlement": "not_implemented",
            },
        )
    path = project_root / (
        "outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/research-contract.json"
    )
    if not path.is_file():
        return EquityEvidence()
    content = path.read_bytes()
    profile = json.loads(content.decode("utf-8-sig"))["execution_profile"]
    if profile["policy"] != "precision_noise_v1":
        raise AdaptiveIdentityError("unexpected equity policy input")
    events = profile["known_events"]
    if digest(events) != profile["event_register_sha256"]:
        raise AdaptiveIdentityError("equity register digest mismatch")
    present = frozenset((date.fromisoformat(row["ex_date"]), row["ts_code"]) for row in events)
    if len(present) != len(events):
        raise AdaptiveIdentityError("duplicate equity evidence")
    return EquityEvidence(
        present=present,
        identity={
            "scope": "partial_known_events_not_absence_proof",
            "path": path.relative_to(project_root).as_posix(),
            "sha256": hashlib.sha256(content).hexdigest(),
            "events": events,
            "cash_and_share_settlement": "not_implemented",
        },
    )


def frozen_contract(project_root: Path, evidence: EquityEvidence) -> dict[str, Any]:
    """Build the only V1 parameter set, including document and evidence identity."""
    return {
        "contract_id": "adaptive_short_v1",
        "revision": 1,
        "years": YEARS,
        "cutoff": CUTOFF.isoformat(),
        "initial_cash_cents": INITIAL_CENTS,
        "cost_bp": COSTS,
        "variants": VARIANTS,
        "history_seen_before": True,
        "execution_evidence": "daily_open_proxy",
        "recommendation_ready": False,
        "parameters": {
            "price_min_yuan": 3,
            "amount_median20_min_yuan": 50_000_000,
            "history_sessions": 61,
            "top_n": 10,
            "max_intents_per_date": 2,
            "single_nav_ratio": "0.20",
            "planned_risk_ratio": "0.005",
            "state_caps": {"strong": "0.80", "neutral": "0.40", "weak": "0"},
            "stop": "clip(2*simple_ATR20/close,0.02,0.06)",
            "buy_limit_ratio": "1.01",
            "exit": "close_decision_next_open;D4_close_to_D5_open;T+1",
            "candidate": "e3<0;e20_prev>=0;e3_ascending;code_ascending",
            "fee_policy": "300ppm_min500c;transfer20_to10_20220429;stamp1000_to500_20230828",
            "factor_policy": "precision_noise_v1_fixed_anchor",
            "market": {
                "proxy": "compound_daily_mainboard_median_pct_chg",
                "sma_sessions": 20,
                "breadth_sessions": 5,
                "strong_breadth_min": "0.55",
                "weak_breadth_max": "0.45",
                "proxy_equal_sma": "neutral",
                "ungated_cap": "0.80",
            },
            "holding": {
                "entry_age": "D1",
                "planned_last_exit": "D5_open",
                "pending_exit_sticky": True,
                "terminal_precedence": [
                    "execution_unknown",
                    "equity_unknown",
                    "resolved",
                    "blocked_exit",
                    "right_censored",
                ],
            },
            "diagnostic_batch": "independent_initial_cash_per_signal_date_no_shared_account",
            "continue_condition": [
                "100_resolved",
                "30_entry_dates",
                "net_mean>0",
                "date_excess>0",
                "no_unbounded_unknown",
            ],
            "statistics": {"block_days": 20, "resamples": 2000, "seed": 20261013},
            "minimum_resolved": 100,
            "minimum_entry_dates": 30,
            "budgets": {
                "preflight_seconds": 1800,
                "probe_seconds": 7200,
                "rss_bytes": 2 * 1024**3,
                "output_bytes": 1024**3,
            },
        },
        "source_fields": SOURCE_FIELDS,
        "equity_evidence": evidence.to_dict(),
        "documents": {
            name: hashlib.sha256((project_root / name).read_bytes()).hexdigest()
            for name in DOCS + (EQUITY_DOCS if "input" in evidence.identity else ())
        },
    }
