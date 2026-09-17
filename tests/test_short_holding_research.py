import pandas as pd
import pytest

from mystery_quant.research.short_holding import evaluate_open_to_close, select_daily_top10


def test_select_daily_top10_is_deterministic():
    frame = pd.DataFrame(
        {"signal_date": ["2024-01-01"] * 3, "ts_code": ["b", "a", "c"], "score": [1, 1, 2]}
    )
    out = select_daily_top10(frame, "score")
    assert out.ts_code.tolist() == ["c", "a", "b"]
    assert out["rank"].tolist() == [1, 2, 3]


def test_evaluate_open_to_close_supports_holding_days():
    candidates = pd.DataFrame({"signal_date": ["2024-01-01"], "ts_code": ["a"], "rank": [1]})
    prices = pd.DataFrame(
        {
            "ts_code": ["a"] * 4,
            "trade_date": pd.date_range("2024-01-01", periods=4),
            "open": [10, 11, 12, 13],
            "close": [10, 11, 14, 13],
        }
    )
    out = evaluate_open_to_close(candidates, prices, holding_days=1, cost_rate=0)
    assert out.net_return.iloc[0] == pytest.approx(14 / 11 - 1)


def test_invalid_price_is_unknown():
    candidates = pd.DataFrame({"signal_date": ["2024-01-01"], "ts_code": ["a"], "rank": [1]})
    prices = pd.DataFrame(
        {
            "ts_code": ["a"] * 3,
            "trade_date": pd.date_range("2024-01-01", periods=3),
            "open": [10, 0, 12],
            "close": [10, 11, 12],
        }
    )
    assert pd.isna(evaluate_open_to_close(candidates, prices).net_return.iloc[0])


def test_shared_calendar_does_not_defer_missing_entry():
    candidates = pd.DataFrame({"signal_date": [20240105], "ts_code": ["a"], "rank": [1]})
    prices = pd.DataFrame(
        {
            "ts_code": ["a", "b", "a", "a"],
            "trade_date": [20240105, 20240108, 20240109, 20240110],
            "open": [10, 11, 12, 13],
            "close": [10, 11, 14, 15],
        }
    )
    out = evaluate_open_to_close(candidates, prices)
    assert out.buy_date.iloc[0] == pd.Timestamp("2024-01-08")
    assert out.exit_date.iloc[0] == pd.Timestamp("2024-01-09")
    assert pd.isna(out.net_return.iloc[0])
    assert pd.isna(out.is_win.iloc[0])


@pytest.mark.parametrize("days", [1, 2, 3])
def test_all_horizons_and_cost(days):
    candidates = pd.DataFrame({"signal_date": ["2024-01-05"], "ts_code": ["a"], "rank": [1]})
    dates = pd.bdate_range("2024-01-05", periods=5)
    prices = pd.DataFrame(
        {"ts_code": ["a"] * 5, "trade_date": dates, "open": [10] * 5, "close": [10, 11, 12, 13, 14]}
    )
    out = evaluate_open_to_close(candidates, prices, days, 0.003)
    assert out.exit_date.iloc[0] == dates[days + 1]
    assert out.net_return.iloc[0] == pytest.approx((11 + days) / 10 - 1 - 0.003)


def test_missing_exit_is_not_deferred_and_does_not_change_selection():
    scores = pd.DataFrame(
        {
            "signal_date": ["2024-01-05"] * 12,
            "ts_code": [f"a{i:02}" for i in range(12)],
            "score": range(12),
        }
    )
    selected = select_daily_top10(scores, "score")
    prices = pd.DataFrame(
        {
            "ts_code": ["a11", "a11", "b", "a11"],
            "trade_date": ["20240105", "20240108", "20240109", "20240110"],
            "open": [10] * 4,
            "close": [10, 10, 10, 99],
        }
    )
    out = evaluate_open_to_close(selected, prices)
    assert len(out) == 10
    assert out.ts_code.tolist() == selected.ts_code.tolist()
    assert out.net_return.isna().all()


def test_selection_omits_invalid_scores_and_keys_and_limits_each_day():
    frame = pd.DataFrame(
        {
            "signal_date": [20240105] * 14 + [20240108],
            "ts_code": [f"a{i:02}" for i in range(14)] + ["a00"],
            "score": [*range(12), float("inf"), "bad", 1],
        }
    )
    out = select_daily_top10(frame, "score")
    assert out.groupby("signal_date").size().tolist() == [10, 1]
    assert out.iloc[0].ts_code == "a11"
    assert out.iloc[-1]["rank"] == 1


def test_duplicate_normalized_keys_are_rejected():
    frame = pd.DataFrame(
        {"signal_date": ["20240105", "2024-01-05"], "ts_code": ["a", "a"], "score": [2, 1]}
    )
    with pytest.raises(ValueError, match="duplicate"):
        select_daily_top10(frame, "score")
    prices = pd.DataFrame(
        {"trade_date": ["20240105"] * 2, "ts_code": ["a"] * 2, "open": [10, 11], "close": [10, 11]}
    )
    with pytest.raises(ValueError, match="duplicate"):
        evaluate_open_to_close(frame.iloc[:1].assign(rank=1), prices)


@pytest.mark.parametrize("cost", [-0.1, 1, float("inf"), float("nan")])
def test_invalid_cost_is_rejected(cost):
    with pytest.raises(ValueError, match="cost_rate"):
        evaluate_open_to_close(pd.DataFrame(), pd.DataFrame(), cost_rate=cost)


@pytest.mark.parametrize("days", [0, 4, True, 1.0])
def test_invalid_horizon_is_rejected(days):
    with pytest.raises(ValueError, match="holding_days"):
        evaluate_open_to_close(pd.DataFrame(), pd.DataFrame(), holding_days=days)


def test_empty_inputs_and_unknown_summary():
    from mystery_quant.research.short_holding import summarize_returns

    candidates = pd.DataFrame(columns=["signal_date", "ts_code", "rank"])
    prices = pd.DataFrame(columns=["trade_date", "ts_code", "open", "close"])
    result = evaluate_open_to_close(candidates, prices)
    assert result.empty
    assert summarize_returns(result)["completion_rate"] == 0
    summary = summarize_returns(pd.DataFrame({"net_return": [0.1, -0.2, None, 0]}))
    assert summary["completion_rate"] == 0.75
    assert summary["win_rate"] == pytest.approx(1 / 3)
    assert summary["unknown_count"] == 1


def test_nonempty_candidates_with_empty_prices_remain_unknown():
    candidates = pd.DataFrame({"signal_date": [20240105], "ts_code": ["a"], "rank": [1]})
    prices = pd.DataFrame(columns=["trade_date", "ts_code", "open", "close"])
    result = evaluate_open_to_close(candidates, prices)
    assert len(result) == 1
    assert pd.isna(result.is_win.iloc[0])


def test_cli_writes_reports_and_respects_cost(tmp_path, monkeypatch):
    import json

    from typer.testing import CliRunner

    from mystery_quant.cli.main import app

    monkeypatch.chdir(tmp_path)
    pd.DataFrame({"signal_date": [20240105], "ts_code": ["000001.SZ"], "score": [1]}).to_csv(
        "scores.csv", index=False
    )
    pd.DataFrame(
        {
            "trade_date": [20240105, 20240108, 20240109, 20240110, 20240111],
            "ts_code": ["000001.SZ"] * 5,
            "open": [10] * 5,
            "close": [10, 10, 12, 13, 14],
            "adj_factor": [1] * 5,
            "up_limit": [20] * 5,
            "down_limit": [5] * 5,
            "is_full_day_suspended": [False] * 5,
        }
    ).to_csv("prices.csv", index=False)
    destination = tmp_path / "outputs" / "study"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "research",
            "short-holding",
            "scores.csv",
            "prices.csv",
            "--output",
            str(destination),
            "--cost-rate",
            "0.01",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "status=succeeded" in result.output
    summary = json.loads((destination / "summary.json").read_text())
    assert summary["1d"]["mean_return"] == pytest.approx(
        1.2 * (1 - 0.01 / 6) * (1 - 0.01 / 3) / ((1 + 0.01 / 6) * (1 + 0.01 / 3)) - 1
    )
    assert len(list(destination.glob("trades_*.csv"))) == 3
    assert (destination / "selected.csv").exists()
    assert json.loads((destination / "parameters.json").read_text())["cost_rate"] == 0.01
    before = (destination / "summary.json").read_bytes()
    failed = runner.invoke(
        app,
        [
            "research",
            "short-holding",
            "scores.csv",
            "prices.csv",
            "--output",
            str(destination),
            "--cost-rate",
            "-1",
        ],
    )
    assert failed.exit_code == 1
    assert (destination / "summary.json").read_bytes() == before
    outside = runner.invoke(
        app,
        [
            "research",
            "short-holding",
            "scores.csv",
            "prices.csv",
            "--output",
            str(tmp_path / "outside"),
        ],
    )
    assert outside.exit_code == 1
    assert not (tmp_path / "outside").exists()


def test_missing_price_column_and_nonfinite_prices_stay_unknown():
    candidates = pd.DataFrame({"signal_date": [20240105], "ts_code": ["a"], "rank": [1]})
    prices = pd.DataFrame(
        {
            "trade_date": [20240105, 20240108, 20240109],
            "ts_code": ["a"] * 3,
            "open": [10, float("inf"), 10],
        }
    )
    assert pd.isna(evaluate_open_to_close(candidates, prices).is_win.iloc[0])
    prices["close"] = 12
    assert pd.isna(evaluate_open_to_close(candidates, prices).net_return.iloc[0])


def test_header_only_csv_publishes_null_metrics(tmp_path, monkeypatch):
    import json

    from mystery_quant.research.workflow import run_short_holding_research

    monkeypatch.chdir(tmp_path)
    scores = tmp_path / "scores.csv"
    prices = tmp_path / "prices.csv"
    pd.DataFrame(columns=["signal_date", "ts_code", "score"]).to_csv(scores, index=False)
    pd.DataFrame(columns=["trade_date", "ts_code", "open", "close"]).to_csv(prices, index=False)
    destination = run_short_holding_research(scores, prices, tmp_path / "outputs" / "empty")
    summary = json.loads((destination / "summary.json").read_text())
    assert summary["1d"]["mean_return"] is None
    assert summary["1d"]["candidate_count"] == 0
    assert pd.read_csv(destination / "trades_1d.csv").empty
