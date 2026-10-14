"""Offline supplier, artifact identity, incomplete coverage and resume counterexamples."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from test_adaptive_short_probe import inputs as inputs
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.data.equity_evidence import (
    COVERAGE,
    SAMPLE_CODES,
    build_diagnostics,
    normalize_packet,
    read_equity_evidence,
    response_packet,
)
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.schemas import DIVIDEND_EVIDENCE_SCHEMA, TABLE_SCHEMAS
from mystery_quant.research import adaptive_short_equity as workflow
from mystery_quant.research.adaptive_short_probe import run_adaptive_short
from mystery_quant.selection.adaptive_short_contract import (
    DOCS,
    EQUITY_DOCS,
    AdaptiveIdentityError,
    digest,
    load_registered_evidence,
)


class SDK:
    def __init__(self, outcomes=None):
        self.outcomes = outcomes or {}
        self.calls = []

    def dividend(self, **params):
        self.calls.append(params)
        code = params["ts_code"]
        outcomes = self.outcomes.get(code)
        result = outcomes.pop(0) if outcomes else dividend(code)
        if isinstance(result, BaseException):
            raise result
        return result.copy()


def dividend(code=SAMPLE_CODES[0], **overrides):
    values = dict.fromkeys(DIVIDEND_EVIDENCE_SCHEMA.source_columns)
    values.update(
        ts_code=code,
        end_date="20201231",
        ann_date="20210301",
        div_proc="实施",
        record_date="20210505",
        ex_date="20210506",
        pay_date="20210506",
        stk_div=0,
        stk_bo_rate=0,
        stk_co_rate=0,
        cash_div=0.1,
        cash_div_tax=0.1,
    )
    values.update(overrides)
    return pd.DataFrame([values])


@pytest.fixture
def project(tmp_path, monkeypatch):
    from mystery_quant.research import adaptive_short_runtime as runtime

    monkeypatch.setattr(runtime, "tree_rss", lambda: 64 * 1024**2)
    monkeypatch.setattr(workflow.time, "sleep", lambda _: None)
    for name in DOCS + EQUITY_DOCS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("offline document fixture", "utf-8")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src/fixture.py").write_text("VERSION=1\n", "utf-8")
    events = [{"ts_code": code, "ex_date": "2021-05-06"} for code in SAMPLE_CODES]
    register = (
        tmp_path
        / "outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/research-contract.json"
    )
    register.parent.mkdir(parents=True)
    register.write_text(
        json.dumps(
            {
                "execution_profile": {
                    "policy": "precision_noise_v1",
                    "known_events": events,
                    "event_register_sha256": digest(events),
                }
            }
        ),
        "utf-8",
    )
    return tmp_path


def run(project, sdk, *, resume=False):
    return workflow.run_equity_sample(
        "offline-equity",
        project_root=project,
        fetcher_factory=lambda: TushareFetcher(sdk),
        provider="offline_fake",
        resume=resume,
    )


def package(project):
    return project / "outputs/adaptive_short_equity/offline-equity/sample"


def test_fixed_request_schema_raw_duplicates_and_matching(project):
    sdk = SDK()
    result = run(project, sdk)
    assert result["research_conclusion"] == "input_limited" and not result["can_start_probe"]
    assert [call["ts_code"] for call in sdk.calls] == list(SAMPLE_CODES)
    assert all(set(call) == {"ts_code", "fields"} for call in sdk.calls)
    assert all(call["fields"] == DIVIDEND_EVIDENCE_SCHEMA.request_fields for call in sdk.calls)
    assert DIVIDEND_EVIDENCE_SCHEMA.dataset not in TABLE_SCHEMAS
    evidence = read_equity_evidence(package(project) / "manifest.json")
    assert evidence["coverage"] == COVERAGE and len(evidence["present"]) == 4
    assert len(evidence["audit"]["matched_legacy"]) == 4
    assert not evidence["audit"]["unmatched_legacy"]
    with pytest.raises(AdaptiveIdentityError, match="overwrite"):
        run(project, sdk)
    assert len(sdk.calls) == 4
    assert not (project / "data/market.duckdb").exists()


@pytest.mark.parametrize("message", ["permission denied SECRET", "积分不足 SECRET"])
def test_permission_redacted_and_stops_all_future_requests(project, message):
    sdk = SDK({SAMPLE_CODES[0]: [RuntimeError(message)]})
    result = run(project, sdk)
    assert len(sdk.calls) == 1 and result["stop_reason"] == "permission_denied"
    assert all("SECRET" not in path.read_text("utf-8") for path in package(project).rglob("*.json"))
    evidence = read_equity_evidence(package(project) / "manifest.json")
    assert evidence["present"] == [] and len(evidence["audit"]["unmatched_legacy"]) == 4


@pytest.mark.parametrize(
    "error, expected",
    [
        (TimeoutError("SECRET"), 12),
        (RuntimeError("too many requests SECRET"), 12),
        (RuntimeError("bad field SECRET"), 4),
    ],
)
def test_retry_categories_and_call_caps(project, error, expected):
    sdk = SDK({code: [error, error, error] for code in SAMPLE_CODES})
    result = run(project, sdk)
    assert len(sdk.calls) == expected == result["supplier_calls"]
    assert result["research_conclusion"] == "input_limited"
    assert read_equity_evidence(package(project) / "manifest.json")["present"] == []
    assert all("SECRET" not in path.read_text("utf-8") for path in package(project).rglob("*.json"))


def test_transport_recovers_without_replacing_fixed_sample(project):
    sdk = SDK({SAMPLE_CODES[0]: [TimeoutError("SECRET"), dividend()]})
    result = run(project, sdk)
    assert result["supplier_calls"] == 5
    assert [row["ts_code"] for row in sdk.calls] == [SAMPLE_CODES[0], *SAMPLE_CODES]


def test_empty_success_and_truncation_never_clear(project):
    sdk = SDK(
        {
            SAMPLE_CODES[0]: [dividend().iloc[:0]],
            SAMPLE_CODES[1]: [pd.concat([dividend(SAMPLE_CODES[1])] * 2000, ignore_index=True)],
        }
    )
    run(project, sdk)
    observations = json.loads((package(project) / "observations.json").read_text("utf-8"))[
        "queries"
    ]
    assert observations[0]["query_status"] == "success_empty"
    assert observations[1]["possible_truncation"]
    assert len(sdk.calls) == 4
    merged = load_registered_evidence(project, package(project) / "manifest.json")
    assert not merged.clear and merged.status(date(2021, 5, 7), SAMPLE_CODES[0]) == "unknown"


@pytest.mark.parametrize(
    "value", [date(2021, 5, 6), pd.Timestamp("2021-05-06"), "2021-05-06", "20210506", 20210506]
)
def test_date_types_have_identical_normalized_economic_values(value):
    response = response_packet(dividend(ex_date=value), SAMPLE_CODES[0], "2026-10-14T00:00:00Z")
    normalized = normalize_packet(response, "r")
    assert normalized["records"][0]["values"]["ex_date"] == "2021-05-06"
    expected = normalize_packet(
        response_packet(dividend(), SAMPLE_CODES[0], response["received_at"]), "r"
    )
    assert normalized == expected


def test_missing_fields_invalid_dates_and_unimplemented_schemes_preserved():
    frame = pd.concat(
        [dividend(ex_date="not-a-date"), dividend(div_proc="预案"), dividend(ts_code=None)],
        ignore_index=True,
    ).drop(columns="pay_date")
    frame["supplier_extra"] = "preserved"
    packet = response_packet(frame, SAMPLE_CODES[0], "2026-10-14")
    assert "supplier_extra" in packet["columns"] and len(packet["rows"]) == 3
    result = build_diagnostics({SAMPLE_CODES[0]: packet}, [])
    assert len(result["normalized_events"]["records"]) == 3
    assert result["observations"]["queries"][0]["missing_fields"] == ["pay_date"]
    assert not result["audit"]["known_events"]
    assert "invalid_ex_date" in result["normalized_events"]["records"][0]["issues"]


def test_conflicting_versions_not_overwritten_or_accepted_as_known():
    frame = pd.concat([dividend(), dividend(), dividend(cash_div=0.2)], ignore_index=True)
    result = build_diagnostics(
        {SAMPLE_CODES[0]: response_packet(frame, SAMPLE_CODES[0], "2026")}, []
    )
    assert len(result["normalized_events"]["records"]) == 3
    assert len(result["audit"]["conflicts"]) == 1 and not result["audit"]["known_events"]
    duplicate = build_diagnostics(
        {SAMPLE_CODES[0]: response_packet(frame.iloc[:2], SAMPLE_CODES[0], "2026")}, []
    )
    assert duplicate["audit"]["duplicates"][0]["rows"] == 2


@pytest.mark.parametrize(
    "target",
    ["responses/000625.SZ.json", "normalized_events.json", "coverage.json", "request.json"],
)
def test_all_evidence_files_verified(project, target):
    run(project, SDK())
    path = package(project) / target
    path.write_text(path.read_text("utf-8") + " ", "utf-8")
    with pytest.raises(DataError, match="verification"):
        read_equity_evidence(package(project) / "manifest.json")
    with pytest.raises(AdaptiveIdentityError):
        load_registered_evidence(project, package(project) / "manifest.json")


@pytest.mark.parametrize("change", ["unlisted", "missing"])
def test_complete_inventory_required_for_equity_consumption(project, change):
    run(project, SDK())
    if change == "unlisted":
        (package(project) / "unlisted.json").write_text("{}", "utf-8")
    else:
        (package(project) / "coverage.json").unlink()
    with pytest.raises(DataError):
        read_equity_evidence(package(project) / "manifest.json")


def test_rehashed_false_clear_claim_still_rejected(project):
    from mystery_quant.dataset.artifacts import file_fingerprint

    run(project, SDK())
    path = package(project) / "coverage.json"
    path.write_text(json.dumps({**COVERAGE, "absence_proved": True}), "utf-8")
    manifest_path = package(project) / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["files"]["coverage.json"] = file_fingerprint(path)
    manifest_path.write_text(json.dumps(manifest), "utf-8")
    with pytest.raises(DataError):
        read_equity_evidence(manifest_path)


def test_interrupt_resume_preserves_calls_completed_responses_and_elapsed(project):
    sdk = SDK({SAMPLE_CODES[1]: [KeyboardInterrupt()]})
    with pytest.raises(KeyboardInterrupt):
        run(project, sdk)
    resources = project / "outputs/adaptive_short_equity/offline-equity/.work/sample-resources.json"
    saved = json.loads(resources.read_text("utf-8"))
    saved["elapsed_seconds"] = 100
    resources.write_text(json.dumps(saved), "utf-8")
    result = run(project, sdk, resume=True)
    assert result["supplier_calls"] == len(sdk.calls) == 5
    assert sum(row["ts_code"] == SAMPLE_CODES[0] for row in sdk.calls) == 1
    final_resources = json.loads((package(project) / "resources.json").read_text("utf-8"))
    assert final_resources["elapsed_seconds"] >= 100
    assert final_resources["limit_output_bytes"] == 100 * 1024**2
    assert read_equity_evidence(package(project) / "manifest.json")["present"]


@pytest.mark.parametrize("kind", ["response", "source", "document", "register"])
def test_resume_rejects_identity_changes_before_supplier(project, kind):
    sdk = SDK({SAMPLE_CODES[1]: [KeyboardInterrupt()]})
    with pytest.raises(KeyboardInterrupt):
        run(project, sdk)
    if kind == "response":
        path = (
            project
            / "outputs/adaptive_short_equity/offline-equity/.work/sample/responses/000625.SZ.json"
        )
    elif kind == "source":
        path = project / "src/fixture.py"
    elif kind == "document":
        path = project / EQUITY_DOCS[0]
    else:
        path = (
            project
            / "outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/research-contract.json"
        )
    path.write_text(path.read_text("utf-8") + " ", "utf-8")
    with pytest.raises(AdaptiveIdentityError):
        run(project, sdk, resume=True)
    assert len(sdk.calls) == 2


@pytest.mark.parametrize("limit", ["elapsed_seconds", "peak_output_bytes"])
def test_exhausted_budget_never_restarts_requests(project, limit):
    sdk = SDK({SAMPLE_CODES[1]: [KeyboardInterrupt()]})
    with pytest.raises(KeyboardInterrupt):
        run(project, sdk)
    path = project / "outputs/adaptive_short_equity/offline-equity/.work/sample-resources.json"
    saved = json.loads(path.read_text("utf-8"))
    saved[limit] = 901 if limit == "elapsed_seconds" else 101 * 1024**2
    path.write_text(json.dumps(saved), "utf-8")
    result = run(project, sdk, resume=True)
    assert result["research_conclusion"] == "budget_exceeded" and len(sdk.calls) == 2
    assert result["supplier_calls"] == 2
    with pytest.raises(AdaptiveIdentityError):
        run(project, sdk, resume=True)


def test_probe_consumes_manifest_without_unlocking_equity_or_future_signal(inputs, monkeypatch):
    from mystery_quant.dataset.adaptive_short import month_features, read_market

    repository, root, _ = inputs
    for name in EQUITY_DOCS:
        (root / name).write_text("offline supplement", "utf-8")
    sdk = SDK()
    run(root, sdk)
    manifest = package(root) / "manifest.json"
    merged = load_registered_evidence(root, manifest)
    assert not merged.clear and merged.present
    start, end = date(2018, 1, 1), date(2018, 1, 31)
    market, _ = read_market(repository, repository.dates, date(2017, 8, 1), end, lambda: None)
    before = month_features(repository, repository.dates, market, start, end, lambda: None)[0]
    result = run_adaptive_short(
        repository, "new-input", project_root=root, preflight_only=True, equity_input=manifest
    )
    assert result["research_conclusion"] == "input_limited"
    directory = Path(result["output_dir"])
    inputs_json = json.loads((directory / "inputs.json").read_text("utf-8"))
    assert inputs_json["missing_input_reasons"] == ["equity_coverage_insufficient"]
    assert inputs_json["equity_input_identity"]["input"]["manifest_sha256"]
    contract = json.loads((directory / "contract.json").read_text("utf-8"))["contract"]
    assert all(name in contract["documents"] for name in EQUITY_DOCS)
    after = month_features(repository, repository.dates, market, start, end, lambda: None)[0]
    pd.testing.assert_frame_equal(before, after)
    with pytest.raises(AdaptiveIdentityError, match="ready"):
        run_adaptive_short(repository, "new-input", project_root=root, equity_input=manifest)


def test_equity_command_help_has_only_fixed_scope_and_invalid_id_never_calls_sdk():
    runner = CliRunner()
    help_result = runner.invoke(app, ["research", "adaptive-short", "equity-sample", "--help"])
    assert help_result.exit_code == 0 and "evidence-id" in help_result.output
    assert "--years" not in help_result.output and "--stocks" not in help_result.output
    result = runner.invoke(
        app, ["research", "adaptive-short", "equity-sample", "--evidence-id", "../escape"]
    )
    assert result.exit_code == 2


def test_provider_configuration_failure_publishes_input_limited_without_requests(project):
    from mystery_quant.data.exceptions import DataConfigurationError

    def unavailable():
        raise DataConfigurationError("safe configuration failure")

    result = workflow.run_equity_sample(
        "offline-equity",
        project_root=project,
        provider="offline_fake",
        fetcher_factory=unavailable,
    )
    assert result["stop_reason"] == "provider_configuration_unavailable"
    supplied = read_equity_evidence(package(project) / "manifest.json")
    assert not supplied["present"] and not supplied["coverage"]["absence_proved"]


def test_consumed_manifest_unknown_cannot_become_settled_pnl(project):
    from dataclasses import replace

    from test_adaptive_short_events import CODE, DAYS, annotated, replay

    run(project, SDK())
    evidence = load_registered_evidence(project, package(project) / "manifest.json")
    sessions = {day: annotated(day) for day in DAYS[1:]}
    for day, value in sessions.items():
        sessions[day] = replace(
            value,
            bars={
                CODE: replace(
                    value.bars[CODE],
                    corporate_action_status=evidence.status(day, CODE),
                )
            },
        )
    row, _ = replay(sessions)
    assert row["status"] == "equity_unknown" and row["net_cents"] is None


def test_new_evidence_tampering_rejects_probe_resume_before_input_reads(inputs, monkeypatch):
    from mystery_quant.research import adaptive_short_probe as probe

    repository, root, _ = inputs
    for name in EQUITY_DOCS:
        (root / name).write_text("offline supplement", "utf-8")
    run(root, SDK())
    manifest = package(root) / "manifest.json"
    original = probe._preflight

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(probe, "_preflight", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_adaptive_short(
            repository,
            "input-resume",
            project_root=root,
            preflight_only=True,
            equity_input=manifest,
        )
    path = package(root) / "responses/000625.SZ.json"
    path.write_text(path.read_text("utf-8") + " ", "utf-8")
    monkeypatch.setattr(probe, "_preflight", original)
    calls = len(repository.calls)
    with pytest.raises(AdaptiveIdentityError):
        run_adaptive_short(
            repository,
            "input-resume",
            project_root=root,
            preflight_only=True,
            equity_input=manifest,
            resume=True,
        )
    assert len(repository.calls) == calls


def test_separate_calendar_and_equity_gaps(inputs):
    repository, root, _ = inputs
    repository.dates = tuple(day for day in repository.dates if day.year >= 2020)
    result = run_adaptive_short(repository, "calendar-gap", project_root=root, preflight_only=True)
    assert result["missing_input_reasons"] == [
        "equity_coverage_insufficient",
        "calendar_warmup_insufficient",
    ]
