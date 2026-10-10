"""Isolated precision-contract propagation, identity and stage-chain regressions."""

import hashlib
import json
from copy import deepcopy

import pandas as pd
import pytest
from test_surge_v2_build import build_environment as build_environment
from test_surge_v2_inputs import repository as repository
from test_surge_v2_study import study_environment as study_environment
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.dataset import surge_v2_build as build
from mystery_quant.dataset import surge_v2_workflow as audit
from mystery_quant.research import surge_v2_freeze as freeze
from mystery_quant.research import surge_v2_review as review
from mystery_quant.research import surge_v2_study as study
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract, SurgeV2IdentityError


def precision_contract(events=None):
    events = events or []
    profile = {
        "policy": "precision_noise_v1",
        "absolute_tolerance": "0.0005",
        "relative_tolerance": "0.0005",
        "rounding": "ROUND_HALF_UP_3dp",
        "anchor": "fixed_signal_factor",
        "known_event_precedence": True,
        "reference_price_required": "adjacent_market_close_equals_pre_close_cents",
        "event_register_scope": "partial_known_events_assumption_not_absence_proof",
        "unknown_policy": "retain_unknown_no_settlement",
        "event_evidence_use": "close_obligation_only_not_open_selection",
        "known_events": events,
        "event_register_sha256": hashlib.sha256(
            json.dumps(events, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }
    return SurgeV2Contract(execution_profile_json=json.dumps(profile, sort_keys=True))


def test_exact_contract_roundtrip_and_defaults_preserve_strict():
    strict = SurgeV2Contract()
    assert "execution_profile" not in strict.to_dict()
    assert strict.known_corporate_events is None
    assert SurgeV2Contract.from_dict(strict.to_dict()) == strict
    contract = precision_contract()
    assert contract.factor_policy == "precision_noise_v1"
    assert contract.known_corporate_events == frozenset()
    assert SurgeV2Contract.from_dict(contract.to_dict()).to_dict() == contract.to_dict()


@pytest.mark.parametrize(
    "change", ["tolerance", "hash", "duplicate", "date", "source", "budget", "extra"]
)
def test_policy_event_identity_and_research_parameter_tampering_rejected(change):
    event = {
        "ts_code": "000001.SZ",
        "ex_date": "2018-01-08",
        "source": "https://example.test/notice.pdf",
        "source_sha256": "a" * 64,
    }
    value = deepcopy(precision_contract([event]).to_dict())
    profile = value["execution_profile"]
    if change == "tolerance":
        profile["relative_tolerance"] = "0.001"
    elif change == "hash":
        profile["event_register_sha256"] = "0" * 64
    elif change == "duplicate":
        profile["known_events"].append(event)
    elif change == "date":
        profile["known_events"][0]["ex_date"] = "2027-01-01"
    elif change == "source":
        profile["known_events"][0]["source_sha256"] = ""
    elif change == "budget":
        value["parameters"]["rules"]["recipe_count"] = 1
    else:
        profile["implicit_clear"] = True
    with pytest.raises((SurgeV2IdentityError, ValueError)):
        SurgeV2Contract.from_dict(value)


def test_audit_resume_rejects_contract_policy_switch(repository, tmp_path, monkeypatch):
    original = audit._read_month

    def stop(*args, **kwargs):
        raise RuntimeError("offline interruption")

    monkeypatch.setattr(audit, "_read_month", stop)
    with pytest.raises(RuntimeError):
        audit.audit_surge_v2_inputs(
            repository, "precision", project_root=tmp_path, contract=precision_contract()
        )
    monkeypatch.setattr(audit, "_read_month", original)
    with pytest.raises(SurgeV2IdentityError, match="contract code or calendar"):
        audit.audit_surge_v2_inputs(repository, "precision", project_root=tmp_path, resume=True)


def test_cli_invalid_contract_stops_before_database_access(tmp_path):
    value = precision_contract().to_dict()
    value["execution_profile"]["policy"] = "unsafe"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    result = CliRunner().invoke(
        app,
        [
            "research",
            "surge-v2",
            "audit",
            "--research-id",
            "precision",
            "--cutoff",
            "2026-09-10",
            "--execution-contract",
            str(path),
            "--log-file",
            "outputs/surge_peer_v2/precision/logs/test.log",
            "--no-progress",
        ],
    )
    assert result.exit_code == 2


def test_precision_audit_build_study_readonly_review_and_freeze_chain(
    study_environment, tmp_path, monkeypatch
):
    repo = study_environment
    signal = repo.dates[-5]
    factors = repo.frames["raw.stock_adj_factor"]
    factors.loc[factors.ts_code.eq("000001.SZ") & factors.trade_date.gt(signal), "adj_factor"] = (
        1.0001
    )
    monkeypatch.setattr(review, "SEGMENTS", ("2018",))
    contract = precision_contract()
    parent = audit.audit_surge_v2_inputs(
        repo, "precision", project_root=tmp_path, contract=contract
    )
    output = build.build_surge_v2_dataset(repo, "precision", project_root=tmp_path)
    all_events = [pd.read_csv(p) for p in output.output_dir.rglob("events.csv.gz")]
    events = pd.concat(all_events, ignore_index=True)
    assert set(events.factor_policy) == {"precision_noise_v1"}
    result = study.run_surge_v2_study(repo, "precision", project_root=tmp_path)
    states = [
        json.loads(p.read_text(encoding="utf-8")) for p in result.output_dir.rglob("account.json")
    ]
    assert len(states) == 96
    assert all(s["factor_policy"] == "precision_noise_v1" for s in states)
    trades = [t for s in states for t in s["trades"]]
    assert trades and any(t["factor_evidence_status"] == "assumed_precision_noise" for t in trades)
    verified = review.review_surge_v2_study(repo, "precision", project_root=tmp_path)
    assert verified.verification_passed
    stopped = freeze.freeze_surge_v2_recipe(repo, "precision", project_root=tmp_path)
    assert stopped.freeze_status == "no_candidate"
    saved = json.loads((parent.output_dir / "contract.json").read_text(encoding="utf-8"))
    assert saved == contract.to_dict()
    assert "post_hoc_execution_revision" in saved["pollution_disclosure"]
