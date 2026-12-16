"""Advance only a company's fully reviewed, source-bound window, never a global gap."""
from ..financial_review import financial_risk_evidence
from .announcement_review import VERSION, decision_has_evidence, validate_review
from .contracts import EXPERIMENT_SCHEMA, REVIEW_SCHEMA, aware


def _reusable(review, candidate, report):
    # Archive readers retain the frozen conclusions. Advancing a new window
    # additionally needs evidence meeting today's checks, even for v7/v8 inputs.
    versioned = review.get('review_version') == VERSION
    if report.get('schema_version') in {REVIEW_SCHEMA, EXPERIMENT_SCHEMA} and not versioned:
        return False
    for item in review.get('announcements', []):
        note = item.get('semantic_decision') if isinstance(item, dict) else None
        if not decision_has_evidence(note) or note['decision'] != 'no_adverse_identified':
            return False
    if versioned:
        end = aware(review['query_cutoff_at'])
        if not aware(review['covered_until_at']) <= end <= aware(report.get('news_cutoff_at', report['published_at'])):
            return False
        validate_review(review, cutoff=end, security_id=candidate['security_id'], symbol=candidate['symbol'])
    if versioned or 'financial_facts' in review:
        facts = review.get('financial_facts')
        if not isinstance(facts, dict) or review.get('financial_status') != 'available':
            return False
        flags, missing = financial_risk_evidence(facts.get('profit'), facts.get('cash_flow'))
        if flags or missing or review.get('financial_risk_flags'):
            return False
    return True


def company_query_windows(archives, candidates, *, start, cutoff):
    begin, end = aware(start), aware(cutoff)
    reports = sorted((a['report'] for a in archives[:40] if a['report'].get('published_at')),
                     key=lambda report: aware(report['published_at']))
    result = {}
    for candidate in candidates:
        verified = {}
        for report in reports:
            published = aware(report['published_at'])
            if published >= end:
                continue
            rows = report.get('watch_candidates', report.get('focus_candidates', []))
            row = next((r for r in rows if r.get('security_id') == candidate['security_id']
                        and r.get('symbol') == candidate['symbol'] and r.get('name') == candidate['name']), None)
            review = row.get('company_review', {}) if row else {}
            if review.get('status') != 'ready' or review.get('risk_status') != 'clear' or not review.get('evidence_ids'):
                continue
            try:
                if not _reusable(review, candidate, report):
                    continue
                origin = aware(review['query_start_at'])
                covered = aware(review['covered_until_at'])
                requested = aware(review['directory_evidence']['requested_at'])
                if not max(origin, begin) < covered == requested <= published:
                    continue
                # Reconstruct the part of the chain needed for this request.
                # An inherited coverage_origin_at alone cannot prove earlier work.
                if origin > begin:
                    link = review['prior_window_evidence']
                    parent = verified.get(link['report_id'])
                    if (not parent or parent['prior_window_evidence'] != link
                            or aware(parent['start_at']) != origin):
                        continue
                    origin = aware(parent['coverage_origin_at'])
            except (KeyError, TypeError, ValueError):
                continue
            window = {'start_at': covered.isoformat(), 'coverage_origin_at': origin.isoformat(),
                'prior_window_evidence': {'report_id': report['report_id'], 'covered_until_at': covered.isoformat(),
                    'evidence_ids': list(review['evidence_ids'])}}
            verified[report['report_id']] = window
            old = result.get(candidate['security_id'])
            if not old or aware(old['start_at']) < covered:
                result[candidate['security_id']] = window
    return result
