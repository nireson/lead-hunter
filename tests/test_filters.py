from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import NOW, make_lead, make_raw
from leadhunter.config import Criteria
from leadhunter.filters import (
    dedupe_leads,
    dedupe_raw,
    meets_criteria,
    normalize_url,
    prefilter,
)
from leadhunter.models import LeadType, RawLead, RemoteStatus

CUTOFF = NOW - timedelta(days=7)


def test_prefilter_matches_whole_words_only() -> None:
    criteria = Criteria(include_keywords=["AI", "python"])
    leads = [
        make_raw(url="https://a.example/1", text="Building AI tools for newsrooms"),
        make_raw(url="https://a.example/2", text="She said the maintenance window is Friday"),
        make_raw(url="https://a.example/3", text="Python contractor wanted"),
    ]
    kept = prefilter(leads, criteria, CUTOFF)
    assert [lead.url for lead in kept] == ["https://a.example/1", "https://a.example/3"]


def test_prefilter_excludes_and_drops_old_leads() -> None:
    criteria = Criteria(exclude_keywords=["unpaid"])
    leads = [
        make_raw(url="https://a.example/1", text="Unpaid internship"),
        make_raw(url="https://a.example/2", text="Paid gig", published_at=NOW - timedelta(days=30)),
        make_raw(url="https://a.example/3", text="Paid gig", published_at=NOW - timedelta(days=1)),
        make_raw(url="https://a.example/4", text="Undated but fine"),
    ]
    kept = prefilter(leads, criteria, CUTOFF)
    assert [lead.url for lead in kept] == ["https://a.example/3", "https://a.example/4"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://WWW.Example.org/jobs/1/?utm_source=rss&utm_medium=feed",
            "https://example.org/jobs/1",
        ),
        ("https://example.org/jobs/1#apply", "https://example.org/jobs/1"),
        ("https://example.org/item?id=5&ref=hn", "https://example.org/item?id=5&ref=hn"),
        ("https://example.org/item?b=2&a=1", "https://example.org/item?a=1&b=2"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


def test_dedupe_raw_collapses_cross_posts() -> None:
    leads = [
        make_raw(url="https://example.org/jobs/1", source="Board A"),
        make_raw(url="https://example.org/jobs/1/?utm_source=board-b", source="Board B"),
        make_raw(url="https://example.org/jobs/2"),
    ]
    unique = dedupe_raw(leads)
    assert [lead.source for lead in unique] == ["Board A", "Test"]


def test_dedupe_raw_matches_reposts_by_title_but_keeps_distinct_notices() -> None:
    def item(n: int, title: str, body: str) -> RawLead:
        return make_raw(url=f"https://example.org/doc/{n}", title=title, text=f"{title}\n\n{body}")

    leads = [
        item(1, "Senior Editor", "Remote. $90k. Apply by Dec 1."),
        item(2, "Senior Editor", "Remote. $90k. Apply by Dec 1."),  # same job, new URL
        item(3, "Notice of Closed Meetings", "Study section: cancer biology, Jan 5."),
        item(4, "Notice of Closed Meetings", "Study section: neuroscience, Jan 9."),
    ]
    unique = dedupe_raw(leads)
    assert [lead.url[-1] for lead in unique] == ["1", "3", "4"]


def test_pay_rejection_quotes_the_post() -> None:
    criteria = Criteria(min_hourly_rate=90)
    lead = make_lead(pay_hourly_max=17, pay_stated=True, pay_text="USD 3,000/month")
    assert meets_criteria(lead, criteria) == (
        False,
        "pay $17/hr < $90/hr (post says: USD 3,000/month)",
    )


def test_salary_range_clears_bar_if_top_end_does() -> None:
    criteria = Criteria(min_hourly_rate=50)
    lead = make_lead(pay_hourly_min=15, pay_hourly_max=65, pay_stated=True)
    assert meets_criteria(lead, criteria)[0]


def test_low_pay_is_rejected() -> None:
    criteria = Criteria(min_hourly_rate=50)
    ok, reason = meets_criteria(make_lead(pay_hourly_min=16, pay_hourly_max=16), criteria)
    assert not ok
    assert "pay" in reason


def test_unknown_pay_follows_policy() -> None:
    lead = make_lead()
    assert meets_criteria(lead, Criteria(min_hourly_rate=50, include_unknown_pay=True))[0]
    assert not meets_criteria(lead, Criteria(min_hourly_rate=50, include_unknown_pay=False))[0]


def test_remote_only_drops_onsite_and_hybrid_but_keeps_unknown() -> None:
    criteria = Criteria(remote_only=True)
    assert not meets_criteria(make_lead(remote=RemoteStatus.ONSITE), criteria)[0]
    assert not meets_criteria(make_lead(remote=RemoteStatus.HYBRID), criteria)[0]
    assert meets_criteria(make_lead(remote=RemoteStatus.UNKNOWN), criteria)[0]


def test_confidence_and_type_filters() -> None:
    criteria = Criteria(min_confidence=0.7, lead_types=[LeadType.FREELANCE])
    assert not meets_criteria(make_lead(lead_type=LeadType.FREELANCE, confidence=0.5), criteria)[0]
    assert not meets_criteria(make_lead(lead_type=LeadType.FULLTIME), criteria)[0]
    assert meets_criteria(make_lead(lead_type=LeadType.FREELANCE), criteria)[0]


def test_dedupe_leads_keeps_most_confident_copy() -> None:
    leads = [
        make_lead(url="https://example.org/job/1", confidence=0.6, source="A"),
        make_lead(url="https://example.org/job/1?utm_source=x", confidence=0.9, source="B"),
        make_lead(title="Reporter ", organization="EXAMPLE NEWS", url="https://other.example/x"),
        make_lead(title="Editor", url="https://example.org/job/2"),
    ]
    unique = dedupe_leads(leads)
    assert len(unique) == 2
    assert unique[0].source == "B"
    assert unique[1].title == "Editor"


def test_long_roundup_is_split_into_parts_with_their_own_links() -> None:
    from leadhunter.filters import split_roundups
    from leadhunter.pipeline import answered

    paras = [f"Outlet {i} wants pitches (https://o{i}.example/pitch)" for i in range(30)]
    lead = make_raw(text="\n\n".join(paras), roundup=True)
    parts = split_roundups([lead], 400)
    assert len(parts) > 1
    assert all(p.part_of == lead.fingerprint and p.part_total == len(parts) for p in parts)
    assert parts[0].text.startswith(f"(Part 1 of {len(parts)} of this post)")
    assert parts[0].extra_urls[0] == "https://o0.example/pitch"
    # the original only counts as seen once every part was answered
    assert answered([lead], parts[:-1]) == []
    assert answered([lead], parts) == [lead]
    short = make_raw(url="https://jobs.example.org/2", text="short", roundup=True)
    assert split_roundups([short], 400) == [short]


def test_exclude_keywords_skip_roundups_but_apply_to_their_leads() -> None:
    from leadhunter.filters import meets_criteria, prefilter

    criteria = Criteria(exclude_keywords=["volunteer"])
    roundup = make_raw(text="Paid call... also a volunteer gig", roundup=True)
    assert prefilter([roundup], criteria, NOW - timedelta(days=30)) == [roundup]
    ok, reason = meets_criteria(make_lead(summary="Volunteer editor"), criteria)
    assert not ok and reason == "contains excluded keyword 'Volunteer'"
