"""Fusion + Judge + Critic + calibration — pure, no I/O."""

from __future__ import annotations

import json

import pytest

from nexus.agents.critic import critic
from nexus.agents.judge import parse_response, build_prompt
from nexus_core.fusion import fuse, disagreement, FusedVerdict
from nexus_core.fusion_calibrate import calibrate_alpha, shadow_record


MC = {"redis": 0.85, "payment-service": 0.10, "postgres": 0.05}


def test_fusion_agrees_sharpens():
    llm = {"redis": 0.9, "payment-service": 0.07, "postgres": 0.03}
    v = fuse(MC, llm, alpha=0.7)
    assert v.root_cause == "redis"
    assert v.disagreement is False
    assert v.confidence > 0.8


def test_fusion_disagreement_detected():
    llm = {"redis": 0.1, "payment-service": 0.8, "postgres": 0.1}
    v = fuse(MC, llm, alpha=0.7)
    assert v.disagreement is True
    assert v.math_top == "redis"
    assert v.llm_top == "payment-service"


def test_fusion_math_only_when_no_llm():
    v = fuse(MC, None, alpha=1.0)
    assert v.root_cause == "redis"
    assert v.disagreement is False


def test_fusion_abstains_on_low_confidence():
    flat = {"redis": 0.34, "payment-service": 0.33, "postgres": 0.33}
    v = fuse(flat, flat, alpha=0.7)
    assert v.abstained is True


def test_disagreement_helper():
    assert disagreement(MC, {"redis": 0.9, "payment-service": 0.05, "postgres": 0.05}) is False
    assert disagreement(MC, {"redis": 0.1, "payment-service": 0.8, "postgres": 0.1}) is True


def test_judge_parse_valid():
    raw = json.dumps({"scores": {"redis": 0.9, "payment-service": 0.07, "postgres": 0.03},
                      "abstain": False, "rationale": "r"})
    v = parse_response(raw, list(MC))
    assert v.valid is True
    assert abs(sum(v.candidates.values()) - 1.0) < 1e-9


def test_judge_parse_wrong_keys():
    raw = json.dumps({"scores": {"redis": 0.9, "extra": 0.1}, "abstain": False})
    v = parse_response(raw, list(MC))
    assert v.valid is False


def test_judge_parse_bad_json():
    v = parse_response("not json", list(MC))
    assert v.valid is False


def test_judge_parse_abstain():
    raw = json.dumps({"scores": {"redis": 0.5, "payment-service": 0.3, "postgres": 0.2},
                      "abstain": True, "abstain_reason": "weak evidence"})
    v = parse_response(raw, list(MC))
    assert v.valid is True
    assert v.abstained is True


def test_judge_parse_counter_hypothesis():
    raw = json.dumps({"scores": {"redis": 0.5, "payment-service": 0.3, "postgres": 0.2},
                      "abstain": False, "counter_hypothesis": "cache"})
    v = parse_response(raw, list(MC))
    assert v.counter_hypothesis == "cache"


def test_critic_gather_more_on_disagreement():
    llm = {"redis": 0.1, "payment-service": 0.8, "postgres": 0.1}
    jv = parse_response(json.dumps({"scores": llm, "abstain": False}), list(MC))
    cv = critic(math_candidates=MC, llm_candidates=llm, judge_verdict=jv.as_dict(),
                evidence=[{"component": "redis", "payload": {"metric": "pool_wait_ms"}}])
    assert cv.disagreement is True


def test_critic_rejects_counter_hypothesis_without_evidence():
    llm = {"redis": 0.5, "payment-service": 0.3, "postgres": 0.2}
    jv = parse_response(json.dumps({"scores": llm, "abstain": False,
                                    "counter_hypothesis": "ghost-service"}), list(MC))
    cv = critic(math_candidates=MC, llm_candidates=llm, judge_verdict=jv.as_dict(), evidence=[])
    assert cv.counter_hypothesis == "ghost-service"
    assert cv.counter_hypothesis_accepted is False


def test_calibrate_returns_three_reference_points():
    jv_agree = parse_response(json.dumps({"scores": {"redis": 0.9, "payment-service": 0.07, "postgres": 0.03},
                                         "abstain": False}), list(MC))
    recs = [shadow_record(MC, jv_agree.candidates, "redis") for _ in range(30)]
    res = calibrate_alpha(recs)
    assert 0.5 <= res.fitted_alpha <= 0.95
    assert res.brier_math_only >= 0
    assert res.n_train + res.n_test == 30


def test_build_prompt_contains_candidates():
    p = build_prompt(service="payment-service", candidates=list(MC), math_candidates=MC,
                     evidence=[], topology={"payment-service": ["redis"]})
    data = json.loads(p)
    assert data["candidates"] == list(MC)
    assert "redis" in data["math_posterior"]