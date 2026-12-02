"""Pipeline steps: add businesses (deduped), then crawl, analyse, match, score."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import analyzer, matcher, scoring, signals
from .crawler import Crawler
from .db import Business, Evidence, Lead, NdpcRecord, audit
from .util import domain_of, normalize_name

log = logging.getLogger(__name__)


def add_business(s: Session, **fields) -> tuple[Business, bool]:
    """Insert unless a duplicate exists (same source ref, domain, or name+city)."""
    domain = domain_of(fields.get("website"))
    q = select(Business)
    if fields.get("source_ref"):
        hit = s.scalar(q.where(Business.source_ref == fields["source_ref"]))
        if hit:
            return hit, False
    if domain:
        hit = s.scalar(q.where(Business.domain == domain))
        if hit:
            return hit, False
    key = normalize_name(fields["name"])
    for b in s.scalars(q.where(Business.city == fields.get("city"))):
        if normalize_name(b.name) == key:
            return b, False
    b = Business(domain=domain, **fields)
    s.add(b)
    s.flush()
    return b, True


def crawl(crawler: Crawler, website: str | None):
    """(pages, skip_reason) for one site. Safe to call from worker threads."""
    if not website:
        return [], "no website listed"
    try:
        return crawler.crawl_site(website)
    except Exception as e:  # a broken site must not stop the batch
        return [], f"crawl failed: {type(e).__name__}"


def process_business(s: Session, b: Business, crawler: Crawler, records: list[NdpcRecord], use_claude: bool = True,
                     crawled=None) -> Lead:
    pages, skip = crawled if crawled is not None else crawl(crawler, b.website)
    findings = signals.extract(pages)

    b.evidence.clear()
    for sig in findings.signals:
        b.evidence.append(Evidence(signal=sig.signal, detail=sig.detail[:500], url=sig.url))
    if skip:
        b.evidence.append(Evidence(signal="crawl_skipped", detail=skip, url=b.website or ""))

    info = {"name": b.name, "sector": b.sector, "subsector": b.subsector, "city": b.city, "website": b.website}
    assessment, method = analyzer.assess(info, findings, len(pages), use_claude=use_claude)
    m = matcher.match(b.name, b.domain, b.rc_number, records)

    email = next((e for e in findings.emails if b.domain and e.endswith(b.domain)), None) or (findings.emails[0] if findings.emails else None)
    phone = b.phone or (findings.phones[0] if findings.phones else None)
    gaps = [g.note for g in assessment.gap_signals]
    total, breakdown = scoring.score(
        b.sector, assessment.sensitive_data, assessment.data_categories, assessment.likely_tier,
        m.status, gaps, bool(email), bool(phone), bool(findings.contact_page), len(pages),
    )

    lead = b.lead or Lead(business=b)
    lead.data_categories = assessment.data_categories
    lead.sensitive_data = assessment.sensitive_data
    lead.likely_tier = assessment.likely_tier
    lead.tier_reason = assessment.tier_reason
    lead.gap_signals = [g.model_dump() for g in assessment.gap_signals]
    lead.analysis_summary = assessment.summary
    lead.analysis_method = method
    lead.ndpc_status = m.status
    lead.ndpc_match_name = m.record_name
    lead.ndpc_match_score = m.score
    lead.ndpc_match_basis = m.basis
    lead.public_email = email
    lead.public_phone = phone
    lead.contact_page = findings.contact_page
    lead.score = total
    lead.score_breakdown = breakdown
    lead.next_step = scoring.next_step(total, m.status, len(pages), bool(email))
    s.add(lead)
    audit(s, "lead_scored", f"{b.name}: {total} ({method}, {m.status}, {len(pages)} pages)")
    return lead


def run(s: Session, crawler: Crawler | None = None, limit: int | None = None, refresh: bool = False,
        use_claude: bool = True, sector: str | None = None, workers: int = 1) -> int:
    """Score businesses. workers > 1 crawls that many different sites at once; each
    site still gets the polite per-page delay. Database writes stay on this thread."""
    crawler = crawler or Crawler()
    records = list(s.scalars(select(NdpcRecord)))
    q = select(Business)
    if sector:
        q = q.where(Business.sector == sector)
    todo = [b for b in s.scalars(q).all() if refresh or not b.lead]
    if limit:
        todo = todo[:limit]
    log.info("%d businesses to score with %d worker(s)", len(todo), workers)
    done = 0

    def score_one(b, crawled):
        nonlocal done
        try:
            process_business(s, b, crawler, records, use_claude, crawled)
            s.commit()
            done += 1
            log.info("[%d/%d] scored %s", done, len(todo), b.name)
        except Exception:  # keep the batch going, log the failure
            s.rollback()
            log.exception("failed on %s", b.name)

    if workers <= 1:
        for b in todo:
            score_one(b, None)
        return done
    jobs = [(b.id, b.website) for b in todo]
    by_id = {b.id: b for b in todo}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(crawl, crawler, site): bid for bid, site in jobs}
        for f in as_completed(futures):
            score_one(by_id[futures[f]], f.result())
    return done
