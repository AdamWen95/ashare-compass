"""A fetched table or a saved note alone cannot clear a company review."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json

import pytest

from ashare_daily import financial_review as finance
from ashare_daily.premarket.announcement_review import (
    apply_local_decision, company_progress, decision_filename, finalize_review, validate_review,
)
from ashare_daily.premarket.company import merge_company_reviews
from ashare_daily.premarket.company_windows import company_query_windows
from ashare_daily.premarket.observation_candidates import finalize_observations, preselect_observations
from test_company_review_pipeline import decision, END, SEEN, START
from test_premarket_observation_candidates import inputs


def _announcement_review(rows):
    return finalize_review({
        "window_status": "complete", "gaps": [], "announcements": rows,
        "directory_evidence": {"requested_at": SEEN}, "evidence_ids": ["directory"],
        "query_start_at": START, "query_cutoff_at": END,
    })


def _next_window(candidate, review):
    report = {
        "schema_version": "premarket-brief-v8", "report_id": "old", "published_at": "2026-11-07T09:00:00+08:00",
        "watch_candidates": [{**candidate, "company_review": review}],
    }
    return company_query_windows([{"report": report}], [candidate],
        start=START, cutoff="2026-11-08T08:55:00+08:00")


def _merged(tmp_path, monkeypatch, values, announcements=None):
    pre = preselect_observations(*inputs((1,)))
    candidate = pre["candidates"][0]

    def query(operation, symbol, year, quarter, timeout):
        fields = finance.FIELDS[operation]
        row = {key: values.get(key, "1") for key in fields}
        row.update(code=symbol, statDate="2026-09-30", pubDate="2026-10-14")
        return {"status": "ok", "fields": fields, "rows": [row]}

    monkeypatch.setattr(finance, "_run_query", query)
    monkeypatch.setattr(finance, "_now", lambda: datetime.fromisoformat(SEEN))
    packet = finance.collect_financial_review(candidates=[candidate], target_date=pre["market_as_of_date"],
        cutoff_at=SEEN, output_directory=tmp_path / "out", cache_directory=tmp_path / "cache")
    reviews = merge_company_reviews(pre, {"a0": _announcement_review(announcements or [])}, packet)
    result = finalize_observations(pre, company_reviews=reviews, stance={}, events=[])
    return candidate, reviews["a0"], result


@pytest.mark.parametrize(("missing", "label"), [
    ("netProfit", "净利润"), ("epsTTM", "每股收益"), ("CFOToNP", "经营现金流/净利润"),
])
def test_available_tables_with_unreadable_risk_fields_stay_conditional(tmp_path, monkeypatch, missing, label):
    candidate, review, result = _merged(tmp_path, monkeypatch, {missing: ""})
    assert review["financial_status"] == "available"
    assert review["financial_risk_flags"] == []
    assert review["status"] == "partial" and review["risk_status"] == "review_required"
    assert "covered_until_at" not in review
    assert review["financial_risk_missing_fields"] == [missing]
    assert company_progress(review)["processing_complete"] and not company_progress(review)["window_review_complete"]
    row, = result["watch_candidates"]
    assert row["observation_status"] == "conditional" and not result["excluded"]
    assert any(label in reason for reason in row["observation_risks"])
    assert not _next_window(candidate, review)


def test_missing_optional_fields_and_numeric_zero_do_not_block_a_complete_review(tmp_path, monkeypatch):
    candidate, review, result = _merged(tmp_path, monkeypatch,
        {"CFOToNP": "0", "epsTTM": "0.00", "ebitToInterest": "", "gpMargin": ""})
    assert review["status"] == "ready" and review["risk_status"] == "clear"
    assert review["financial_gaps"] and company_progress(review)["window_review_complete"]
    assert result["watch_candidates"][0]["observation_status"] == "verified"
    assert _next_window(candidate, review)["a0"]["start_at"] == SEEN


def test_unreadable_field_does_not_mask_known_financial_or_announcement_risk(tmp_path, monkeypatch):
    _, review, result = _merged(tmp_path, monkeypatch, {"netProfit": "-1", "CFOToNP": ""},
        [{"body_status": "extracted", "semantic_status": "reviewed", "risk_status": "adverse"}])
    assert review["financial_risk_flags"] == [finance.NEGATIVE_PROFIT]
    assert review["risk_status"] == "adverse"
    assert not result["watch_candidates"] and result["excluded"][0]["security_id"] == "a0"


def _note():
    candidate = {"security_id": "a0", "symbol": "sh.600000", "name": "样本"}
    text = "证券代码：600000 证券简称：样本\n本次会议采用网络互动方式召开，公司将及时回答投资者提问。"
    item = {
        "body_status": "extracted", "risk_status": "review_required", "first_seen_at": SEEN,
        "fetched_at": SEEN, "original_url": "https://static.cninfo.com.cn/finalpage/2026-11-05/1.pdf",
        "content_hash": "a" * 64, "text_hash": hashlib.sha256(text.encode()).hexdigest(),
    }
    return candidate, item, text, decision(item, candidate, text)


@pytest.mark.parametrize("bad", [
    {"quotes": [" \t\n　    "]}, {"quotes": ["         本次会议"]},
    {"rationale": " \t\n　        "}, {"rationale": "说明" + "\u200b" * 12},
])
def test_blank_or_padded_review_cannot_clear_a_new_announcement(tmp_path, bad):
    candidate, item, text, note = _note()
    note.update(bad)
    (tmp_path / decision_filename(item, candidate)).write_text(json.dumps(note), encoding="utf-8")
    with pytest.raises(ValueError):
        apply_local_decision(item, candidate, text, tmp_path, cutoff=END)


@pytest.mark.parametrize("bad", [
    {"quotes": [" " * 8]}, {"rationale": " " * 10}, {"reviewer_kind": "unsupported"},
    {"quotes": []}, {"quotes": [None]},
])
def test_old_blank_or_malformed_decisions_remain_readable_but_do_not_advance_windows(bad):
    candidate, item, _, note = _note()
    note.update(bad)
    item.update(semantic_status="reviewed", risk_status="clear", semantic_decision=note)
    review = _announcement_review([item])
    review.update(financial_status="available", financial_facts={
        "profit": {"netProfit": "1", "epsTTM": "0.1"}, "cash_flow": {"CFOToNP": "1"}})
    before = deepcopy(review)
    validate_review(review, cutoff=END, security_id="a0", symbol=candidate["symbol"])
    assert not _next_window(candidate, review)
    assert review == before


def test_old_missing_risk_field_cannot_advance_window_despite_frozen_clear_status():
    candidate, item, _, note = _note()
    item.update(semantic_status="reviewed", risk_status="clear", semantic_decision=note)
    review = _announcement_review([item])
    review.update(financial_status="available", financial_facts={
        "profit": {"netProfit": "1", "epsTTM": "0.1"}, "cash_flow": {"CFOToNP": ""}})
    before = deepcopy(review)
    assert not _next_window(candidate, review)
    assert review == before
    review["financial_facts"]["cash_flow"]["CFOToNP"] = "1"
    assert _next_window(candidate, review)["a0"]["start_at"] == SEEN


@pytest.mark.parametrize("fault", ["unversioned", "request_after_cutoff", "decision_after_cutoff"])
def test_current_archives_cannot_advance_using_unbound_or_late_evidence(fault):
    candidate, item, _, note = _note()
    item.update(semantic_status="reviewed", risk_status="clear", semantic_decision=note)
    review = _announcement_review([item])
    review.update(financial_status="available", financial_facts={
        "profit": {"netProfit": "1", "epsTTM": "0.1"}, "cash_flow": {"CFOToNP": "1"}})
    if fault == "unversioned":
        del review["review_version"]
    elif fault == "request_after_cutoff":
        review["directory_evidence"]["requested_at"] = review["covered_until_at"] = "2026-11-07T08:59:00+08:00"
    elif fault == "decision_after_cutoff":
        note["reviewed_at"] = "2026-11-07T08:59:00+08:00"
    assert not _next_window(candidate, review)


def test_linked_window_cannot_bypass_an_invalid_review_or_unavailable_predecessor():
    candidate, item, _, note = _note()
    item.update(semantic_status="reviewed", risk_status="clear", semantic_decision=note)
    old = _announcement_review([item])
    old.update(financial_status="available", financial_facts={
        "profit": {"netProfit": "1", "epsTTM": "0.1"}, "cash_flow": {"CFOToNP": "0"}})
    later = "2026-11-08T08:30:00+08:00"
    latest = deepcopy(old)
    latest.update(query_start_at=SEEN, coverage_origin_at=START,
        query_cutoff_at="2026-11-08T08:55:00+08:00", directory_evidence={"requested_at": later},
        prior_window_evidence={"report_id": "old", "covered_until_at": SEEN, "evidence_ids": ["directory"]},
        announcements=[], evidence_ids=["later-directory"])
    finalize_review(latest)
    archives = [{"report": {"report_id": key, "published_at": published_at,
        "watch_candidates": [{**candidate, "company_review": review}]}}
        for key, published_at, review in [
            ("latest", "2026-11-08T09:00:00+08:00", latest),
            ("old", "2026-11-07T09:00:00+08:00", old),
        ]]
    cutoff = "2026-11-09T08:55:00+08:00"
    windows = company_query_windows(archives, [candidate], start=START, cutoff=cutoff)
    assert windows["a0"]["start_at"] == later
    assert not company_query_windows(archives[:1], [candidate], start=START, cutoff=cutoff)
    latest["prior_window_evidence"]["evidence_ids"] = ["other"]
    assert company_query_windows(archives, [candidate], start=START, cutoff=cutoff)["a0"]["start_at"] == SEEN
    latest["prior_window_evidence"]["evidence_ids"] = ["directory"]
    note["quotes"] = [" " * 8]
    assert not company_query_windows(archives, [candidate], start=START, cutoff=cutoff)
    # The current request may start after the gap. The later directory then covers
    # the entire requested interval by itself, without inheriting an older claim.
    windows = company_query_windows(archives, [candidate], start=END, cutoff=cutoff)
    assert windows["a0"]["start_at"] == later and windows["a0"]["coverage_origin_at"] == SEEN
