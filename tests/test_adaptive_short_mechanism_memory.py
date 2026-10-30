"""Narrow execution construction preserves fixed and dynamic event outcomes."""

import pytest
from test_adaptive_short_events import order
from test_adaptive_short_probe import inputs as inputs

from mystery_quant.backtest.adaptive_short_events import replay_event
from mystery_quant.backtest.adaptive_short_mechanism import diagnostic_event
from mystery_quant.dataset.adaptive_short import make_sessions, read_raw
from mystery_quant.dataset.adaptive_short_mechanism import intent_sessions


@pytest.mark.parametrize("change", ["unchanged", "factor", "missing", "suspend"])
def test_narrow_sessions_preserve_event_results(inputs, change):
    repository, _, _ = inputs
    calendar = repository.dates
    signal = next(day for day in calendar if day.isoformat() == "2018-01-22")
    position = calendar.index(signal)
    days = calendar[position : position + 6]
    intent = order(event_id="narrow", signal_date=signal, ts_code="000001.SZ", limit_cents=100000)
    if change == "factor":
        frame = repository.frames["raw.stock_adj_factor"]
        frame.loc[frame.trade_date.eq(days[3]) & frame.ts_code.eq(intent.ts_code), "adj_factor"] = 2
    elif change == "missing":
        frame = repository.frames["raw.stock_daily"]
        repository.frames["raw.stock_daily"] = frame.loc[
            ~(frame.trade_date.eq(days[2]) & frame.ts_code.eq(intent.ts_code))
        ]
    elif change == "suspend":
        obs = repository.observations["raw.stock_suspend"]
        obs.loc[obs.partition_date.eq(days[5]), "observation_status"] = "failed"
    raw, observations, _ = read_raw(repository, days[0], days[-1], lambda: None)
    full = make_sessions(raw, observations, days)
    narrow = intent_sessions(raw, observations, days, [intent], lambda: None)
    assert diagnostic_event(intent, days, full) == diagnostic_event(intent, days, narrow)
    from mystery_quant.strategies.surge_v2_policy import SurgeV2Session

    close_signals = {day: (-0.01, "neutral") for day in days}
    a = replay_event(
        intent, days, lambda day: full.get(day, SurgeV2Session(day, {}, {})), close_signals
    )
    b = replay_event(
        intent, days, lambda day: narrow.get(day, SurgeV2Session(day, {}, {})), close_signals
    )
    assert a == b
