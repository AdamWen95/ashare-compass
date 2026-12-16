"""Combine validated financial facts and announcement checks by security identity."""
from copy import deepcopy

from ..financial_review import financial_risk_evidence

RISK_LABELS = {"netProfit": "净利润", "epsTTM": "每股收益", "CFOToNP": "经营现金流/净利润比率"}


def merge_company_reviews(preselection, announcements, financial_review):
    records = (financial_review or {}).get("records", [])
    financials = {r["security_id"]: r for r in records}
    if len(financials) != len(records):
        raise ValueError("premarket_financial_identity_duplicate")
    result = {}
    for candidate in preselection["candidates"]:
        identity = candidate["security_id"]
        review = deepcopy(announcements.get(identity, {"status": "partial", "risk_status": "unknown", "evidence_ids": []}))
        financial = financials.get(identity, {})
        detected, missing = financial_risk_evidence(financial.get("profit"), financial.get("cash_flow"))
        flags = list(financial.get("risk_flags", [])) or detected
        gaps = list(financial.get("gaps", []))
        if not financial:
            gaps.append("本期未取得财务资料，不能解释为没有风险")
        elif missing and financial.get("status") == "available":
            labels = "、".join(RISK_LABELS[field] for field in missing)
            gaps.append(f"财务接口已返回两张表，但缺少{labels}，相关风险仍待核查。")
        review.update(financial_status=financial.get("status", "unavailable"), financial_risk_flags=flags,
            financial_risk_missing_fields=missing,
            financial_gaps=gaps, financial_facts={key: deepcopy(financial.get(key)) for key in ("profit", "cash_flow")},
            financial_provenance=deepcopy(financial.get("provenance", {})))
        if financial.get("status") != "available" or missing:
            review["status"] = "partial"
            if review.get("risk_status") == "clear":
                review["risk_status"] = "review_required"
        if flags and review.get("risk_status") != "adverse":
            review["risk_status"] = "review_required"
        if review.get("status") != "ready" or review.get("risk_status") != "clear":
            review.pop("covered_until_at", None)
        result[identity] = review
    return result
