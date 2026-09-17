import json
from datetime import date, timedelta
from decimal import Decimal

from mystery_quant.backtest.context import AccountLimits, CandidateIntent, CloseEvent
from mystery_quant.backtest.engine import run_account
from mystery_quant.backtest.metrics import account_metrics
from mystery_quant.backtest.report import build_account_report
from mystery_quant.strategies.swing_policy import OpenEvent


def sessions(count: int) -> tuple[date, ...]:
    start = date(2026, 9, 17)
    return tuple(start + timedelta(days=offset) for offset in range(count))


def make_open(
    session: date,
    code: str,
    price: int = 1_000,
    *,
    factor: str = "1",
    down_limit: int = 900,
    evidence_status: str = "known",
) -> OpenEvent:
    return OpenEvent(
        session_date=session,
        ts_code=code,
        open_cents=price,
        pre_close_cents=1_000,
        up_limit_cents=1_100,
        down_limit_cents=down_limit,
        evidence_status=evidence_status,
        adj_factor=Decimal(factor),
    )


def make_close(
    session: date,
    code: str,
    price: int = 1_000,
    *,
    factor: str = "1",
    evidence_status: str = "known",
) -> CloseEvent:
    return CloseEvent(
        session_date=session,
        ts_code=code,
        close_cents=price,
        adj_factor=Decimal(factor),
        evidence_status=evidence_status,
    )


def candidate(signal_date: date, code: str, rank: int = 1) -> CandidateIntent:
    return CandidateIntent(signal_date=signal_date, ts_code=code, rank=rank)


def test_account_matches_reference_buy_sell_cash_arithmetic() -> None:
    calendar = sessions(3)
    result = run_account(
        calendar,
        [candidate(calendar[0], "000001.SZ")],
        [
            make_open(calendar[1], "000001.SZ"),
            make_open(calendar[2], "000001.SZ", 1_020),
        ],
        [make_close(calendar[1], "000001.SZ", 1_040)],
    )

    assert [fill.side for fill in result.fills] == ["buy", "sell"]
    assert result.fills[0].quantity == 900
    assert result.fills[1].economic_quantity == Decimal("900")
    assert result.fills[1].fees == {
        "commission": 500,
        "transfer": 9,
        "stamp": 459,
        "impact": 918,
    }
    assert result.cash_cents == 5_014_705
    assert result.fills[1].cash_delta_cents == 916_114
    assert result.positions == {}
    assert account_metrics(result).closed_position_count == 1
    assert json.dumps(build_account_report(result), ensure_ascii=True)


def test_missing_entry_adjustment_factor_is_unknown_not_defaulted_to_one() -> None:
    calendar = sessions(2)
    event = OpenEvent(
        session_date=calendar[1],
        ts_code="000001.SZ",
        open_cents=1_000,
        pre_close_cents=1_000,
        up_limit_cents=1_100,
        down_limit_cents=900,
        adj_factor=None,
    )
    result = run_account(
        calendar,
        [candidate(calendar[0], "000001.SZ")],
        [event],
        [],
    )

    assert result.positions == {}
    order = next(order for order in result.orders if order.side == "buy")
    assert order.status == "unknown"
    assert order.reason_code == "missing_adjustment_factor"


def test_daily_entry_pool_and_position_limits_are_applied() -> None:
    calendar = sessions(3)
    first_day_candidates = [
        candidate(calendar[0], f"00000{number}.SZ", number) for number in range(1, 7)
    ]
    first_day_opens = [make_open(calendar[1], item.ts_code) for item in first_day_candidates]
    result = run_account(calendar, first_day_candidates, first_day_opens, [])

    buy_orders = [order for order in result.orders if order.side == "buy"]
    assert len(buy_orders) == 5
    assert sum(order.status == "filled" for order in buy_orders) == 2
    assert sum(order.reason_code == "daily_new_position_limit" for order in buy_orders) == 3

    position_limits = AccountLimits(max_new_positions_per_day=5)
    later_candidates = [
        candidate(calendar[0], "000001.SZ", 1),
        candidate(calendar[0], "000002.SZ", 2),
        candidate(calendar[1], "000003.SZ", 1),
        candidate(calendar[1], "000004.SZ", 2),
        candidate(calendar[1], "000005.SZ", 3),
    ]
    later_opens = [
        make_open(calendar[1], "000001.SZ"),
        make_open(calendar[1], "000002.SZ"),
        make_open(calendar[2], "000003.SZ"),
        make_open(calendar[2], "000004.SZ"),
        make_open(calendar[2], "000005.SZ"),
    ]
    result = run_account(calendar, later_candidates, later_opens, [], limits=position_limits)

    assert len(result.positions) == 4
    assert any(
        order.ts_code == "000005.SZ" and order.reason_code == "maximum_positions"
        for order in result.orders
    )


def test_sell_proceeds_are_not_reused_and_same_name_is_not_rebought() -> None:
    calendar = sessions(3)
    limits = AccountLimits(
        initial_cash_cents=1_000_000,
        max_positions=2,
        per_position_nav_fraction=1.0,
        max_entry_exposure_fraction=1.0,
        reserve_nav_fraction=0.0,
    )
    result = run_account(
        calendar,
        [
            candidate(calendar[0], "000001.SZ", 1),
            candidate(calendar[1], "000001.SZ", 1),
            candidate(calendar[1], "000002.SZ", 2),
        ],
        [
            make_open(calendar[1], "000001.SZ"),
            make_open(calendar[2], "000001.SZ", 1_020),
            make_open(calendar[2], "000002.SZ"),
        ],
        [make_close(calendar[1], "000001.SZ", 1_040)],
        limits=limits,
    )

    assert [(fill.side, fill.ts_code) for fill in result.fills] == [
        ("buy", "000001.SZ"),
        ("sell", "000001.SZ"),
    ]
    assert any(
        order.ts_code == "000001.SZ" and order.reason_code == "recently_sold"
        for order in result.orders
    )
    assert any(
        order.ts_code == "000002.SZ" and order.reason_code == "insufficient_cash_or_exposure"
        for order in result.orders
    )
    assert result.cash_cents == 1_014_705


def test_blocked_exit_is_delayed_without_resetting_first_reason() -> None:
    calendar = sessions(5)
    result = run_account(
        calendar,
        [candidate(calendar[0], "000001.SZ")],
        [
            make_open(calendar[1], "000001.SZ"),
            make_open(calendar[3], "000001.SZ", 900, down_limit=900),
            make_open(calendar[4], "000001.SZ"),
        ],
        [
            make_close(calendar[1], "000001.SZ"),
            make_close(calendar[2], "000001.SZ"),
            make_close(calendar[3], "000001.SZ"),
        ],
    )

    sell_orders = [order for order in result.orders if order.side == "sell"]
    assert len(sell_orders) == 1
    assert sell_orders[0].status == "filled"
    assert sell_orders[0].attempt_count == 2
    assert sell_orders[0].blocked_attempts == [(calendar[3], "sell_at_or_below_down_limit")]
    assert sell_orders[0].reason_code == "no_progress"
    assert result.positions == {}
    assert account_metrics(result).delayed_exit_count == 1


def test_company_action_proxy_keeps_raw_shares_and_marks_economic_units() -> None:
    calendar = sessions(4)
    result = run_account(
        calendar,
        [candidate(calendar[0], "000001.SZ")],
        [
            make_open(calendar[1], "000001.SZ", factor="1"),
            make_open(calendar[3], "000001.SZ", 510, factor="2", down_limit=450),
        ],
        [
            make_close(calendar[1], "000001.SZ", factor="1"),
            make_close(calendar[2], "000001.SZ", 520, factor="2"),
        ],
    )

    sell_fill = next(fill for fill in result.fills if fill.side == "sell")
    assert sell_fill.quantity == 900
    assert sell_fill.economic_quantity == Decimal("1800")
    assert sell_fill.notional_cents == 918_000
    assert sell_fill.corporate_action_proxy is True
    assert [entry.event_type for entry in result.cash_ledger] == ["buy_fill", "sell_fill"]


def test_company_action_proxy_mark_is_retained_when_factor_returns_before_exit() -> None:
    calendar = sessions(5)
    result = run_account(
        calendar,
        [candidate(calendar[0], "000001.SZ")],
        [
            make_open(calendar[1], "000001.SZ", factor="1"),
            make_open(calendar[3], "000001.SZ", 1_020, factor="1"),
        ],
        [
            make_close(calendar[1], "000001.SZ", factor="1"),
            make_close(calendar[2], "000001.SZ", 1_020, factor="2"),
        ],
    )

    sell_fill = next(fill for fill in result.fills if fill.side == "sell")
    assert sell_fill.economic_quantity == Decimal("900")
    assert sell_fill.corporate_action_proxy is True


def test_terminal_stale_position_is_retained_with_stress_valuation() -> None:
    calendar = sessions(3)
    result = run_account(
        calendar,
        [candidate(calendar[0], "000001.SZ")],
        [make_open(calendar[1], "000001.SZ")],
        [make_close(calendar[1], "000001.SZ")],
    )

    position = result.positions["000001.SZ"]
    final_nav = result.nav_history[-1]
    assert position.pending_exit is True
    assert position.first_exit_reason == "information_risk"
    assert position.last_mark_date == calendar[1]
    assert position.mark_quality == "stale_valuation"
    assert final_nav.nav_quality == "stale_valuation"
    assert final_nav.nav_cents > final_nav.stress_nav_cents
    assert final_nav.stale_position_count == 1
    assert not any(fill.side == "sell" for fill in result.fills)
    assert account_metrics(result).stale_position_count == 1
    assert result.stale_valuation_count == 1
    assert result.unvalued_position_count == 0
