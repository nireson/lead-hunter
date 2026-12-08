"""Snapshot replay, recording, contact scrubbing and the due-date columns."""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner
from openpyxl import load_workbook

from conftest import make_lead
from leadhunter.cli import main
from leadhunter.export import RunInfo, due_label, write_workbook
from leadhunter.extract import Extraction, extraction_to_lead, parse_results
from leadhunter.models import Lead, RawLead, Rejection
from leadhunter.scrub import has_contacts, scrub_contacts

ROOT = Path(__file__).parent.parent
SNAPSHOT = ROOT / "snapshots" / "2026-12-08"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"\(?\b\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b")


# --- scrubbing ---------------------------------------------------------------------

# Shapes taken from real SAM.gov and NYC City Record notices (names changed).
SCRUB_CASES = [
    (
        "Please respond with your quote by email to Jane.Doe@usda.example. Solicitation number",
        "Please respond with your quote by email to [email removed]. Solicitation number",
    ),
    (
        "Primary: Jane Roe, Contracting Officer (jane.roe@sepa.doe.example) Alternate: John "
        "Moe, Contracting Officer (john.moe@sepa.doe.example) Any changes",
        "Primary: [name removed], Contracting Officer ([email removed]) Alternate: "
        "[name removed], Contracting Officer ([email removed]) Any changes",
    ),
    (
        "Contract Specialist: Mr. John Q. Public John Public: John.q.public@usace.army.example",
        "Contract Specialist: [name removed] [name removed]: [email removed]",
    ),
    (
        "P.O.C. Dana Smith P.O.C. Email: dana.smith@usda.example",
        "P.O.C. [name removed] P.O.C. Email: [email removed]",
    ),
    (
        "contact Ana Lopez, Senior Project Manager at 718-555-0142 or at alopez@nyc.example",
        "contact [name removed], Senior Project Manager at [phone removed] or at [email removed]",
    ),
    (
        "submitted to the Contracting Officer Tara Jones no later than December 3",
        "submitted to the Contracting Officer [name removed] no later than December 3",
    ),
    (
        "Phone Contact: (202) 555-0199 ext. 12. Fax 202.555.0100",
        "Phone Contact: [phone removed]. Fax [phone removed]",
    ),
]


@pytest.mark.parametrize(("raw", "expected"), SCRUB_CASES)
def test_scrub_removes_contacts(raw: str, expected: str) -> None:
    assert scrub_contacts(raw) == expected
    assert not has_contacts(scrub_contacts(raw))


def test_scrub_keeps_what_a_bidder_needs() -> None:
    text = (
        "Solicitation 36C26227Q0089, NAICS 561730, due 2026-12-15 at 1:00 PM PT. "
        "Site visit at 1166 Athens Tech Dr, Elberton, GA 30635. Contact the Federal "
        "Service Desk. Questions to the Contracting Officer no later than December 14."
    )
    assert scrub_contacts(text) == text


def test_committed_snapshot_and_fixtures_hold_no_emails_or_phone_numbers() -> None:
    paths = [*SNAPSHOT.rglob("*.*"), *(ROOT / "tests" / "fixtures" / "real").glob("*")]
    assert paths
    for path in paths:
        if path.suffix not in (".json", ".csv", ".txt", ".html"):
            continue
        text = path.read_text(encoding="cp1252" if path.suffix == ".csv" else "utf-8")
        assert not EMAIL.search(text), path
        assert not has_contacts(text), path


# --- due dates in code ---------------------------------------------------------------


def raw_bid(**kw) -> RawLead:
    return RawLead(
        source="SAM.gov",
        source_type="samgov",
        url="https://sam.gov/opp/abc/view",
        text="Landscaping Services\nResponses due: 2026-12-15 12:00",
        title="Landscaping Services",
        **kw,
    )


def test_source_due_date_beats_the_models_reading() -> None:
    item = Extraction(
        is_opportunity=True, work_fits=True, title="Landscaping", deadline="2026-12-01"
    )
    lead = extraction_to_lead(item, raw_bid(due_date=date(2026, 12, 15)))
    assert isinstance(lead, Lead)
    assert lead.deadline == date(2026, 12, 15)
    assert lead.deadline_from_source


def test_model_sentinel_date_is_not_a_deadline() -> None:
    item = Extraction(
        is_opportunity=True, work_fits=True, title="Annual program", deadline="2099-01-01"
    )
    lead = extraction_to_lead(item, raw_bid(open_ended=True))
    assert isinstance(lead, Lead)
    assert lead.deadline is None
    assert "Open-ended" in (lead.match_reason or "")


def test_due_label_reads_like_a_person_wrote_it() -> None:
    today = date(2026, 12, 8)
    assert due_label(date(2026, 12, 15), today) == "Dec 15, 7 days"
    assert due_label(date(2026, 12, 8), today) == "Dec 8, today"
    assert due_label(date(2026, 12, 9), today) == "Dec 9, 1 day"
    assert due_label(date(2027, 1, 7), today) == "Jan 7, 2027, 30 days"


def test_workbook_labels_model_text_and_cleans_control_characters(tmp_path: Path) -> None:
    lead = make_lead(
        title="NYCHA\x1as floor tile contract",
        summary="Call 212-555-0100",
        deadline=date(2026, 12, 15),
    )
    rejected = [Rejection(stage="closed", reason="closed 2026-12-04, per source", title="X\x1a")]
    path = write_workbook(
        [lead], tmp_path / "w.xlsx", info=RunInfo(generated=date(2026, 12, 8), rejected=rejected)
    )
    wb = load_workbook(path)
    ws = wb["All leads"]
    header = [c.value for c in ws[1]]
    assert "Why it fits (model)" in header and "Summary (model)" in header
    assert ws.cell(2, 1).value == "NYCHA's floor tile contract"
    assert ws.cell(2, header.index("Summary (model)") + 1).value == "Call [phone removed]"
    assert ws.cell(2, header.index("Days left") + 1).value == 7
    overview = [c.value for c in wb["Overview"]["A"] if c.value]
    assert any("written by the language model" in str(v) for v in overview)
    assert wb["Filtered out"].cell(2, 1).value == "Closed"


# --- recording and replay ---------------------------------------------------------------


def test_parse_results_records_answers_by_url() -> None:
    leads = [
        raw_bid(),
        RawLead(source="S", source_type="samgov", url="https://sam.gov/opp/x/view", text="t"),
    ]
    reply = json.dumps(
        {"results": [{"index": 0, "is_opportunity": True, "work_fits": True, "title": "A"}]}
    )
    recorder: dict[str, list] = {}
    parsed = parse_results(reply, leads, recorder)
    assert len(parsed.leads) == 1
    assert recorder["https://sam.gov/opp/abc/view"][0]["title"] == "A"
    assert "index" not in recorder["https://sam.gov/opp/abc/view"][0]
    assert recorder["https://sam.gov/opp/x/view"] == []  # no answer is recorded too


@pytest.mark.parametrize(("config", "kept"), [("site-contractor", 9), ("video-studio", 5)])
def test_snapshot_replay_reproduces_the_recorded_run(
    tmp_path: Path, config: str, kept: int
) -> None:
    """The committed snapshot plus recorded answers give the counts the docs state."""
    out = tmp_path / f"{config}.xlsx"
    result = CliRunner().invoke(
        main,
        [
            "run",
            "-c",
            str(ROOT / "examples" / f"{config}.yaml"),
            "--from-snapshot",
            str(SNAPSHOT),
            "-o",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    assert f"{kept} leads kept" in result.output
    assert "no network" in result.output
    wb = load_workbook(out)
    assert wb["All leads"].max_row == kept + 1
    stages = {row[0] for row in wb["Filtered out"].iter_rows(min_row=2, values_only=True)}
    assert {"Closed", "Repost", "Model"} <= stages
    model = [c.value for c in wb["Overview"]["B"] if c.value]
    assert any("qwen3.5:9b answers recorded" in str(v) for v in model)


def test_snapshot_without_recorded_answers_explains_what_to_do(tmp_path: Path) -> None:
    snap = tmp_path / "snap"
    shutil.copytree(SNAPSHOT, snap, ignore=shutil.ignore_patterns("answers"))
    result = CliRunner().invoke(
        main,
        ["run", "-c", str(ROOT / "examples" / "video-studio.yaml"), "--from-snapshot", str(snap)],
    )
    assert result.exit_code != 0
    assert "--ollama MODEL --record" in result.output


def test_record_needs_a_snapshot_and_a_model(tmp_path: Path) -> None:
    config = str(ROOT / "examples" / "video-studio.yaml")
    result = CliRunner().invoke(main, ["run", "-c", config, "--record", "--collect-only"])
    assert result.exit_code != 0 and "--from-snapshot" in result.output
    result = CliRunner().invoke(
        main, ["run", "-c", config, "--from-snapshot", str(SNAPSHOT), "--record"]
    )
    assert result.exit_code != 0 and "--ollama" in result.output


def test_snapshot_manifest_is_dated() -> None:
    manifest = json.loads((SNAPSHOT / "snapshot.json").read_text())
    when = datetime.fromisoformat(manifest["retrieved_at"])
    assert when.astimezone(UTC).date() == date(2026, 12, 8)
    assert set(manifest["configs"]) == {"site-contractor.yaml", "video-studio.yaml"}
