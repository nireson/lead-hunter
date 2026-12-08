from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import FIXTURES, make_raw
from leadhunter.config import Criteria, LLMSettings, Profile
from leadhunter.extract import (
    OUTPUT_SCHEMA,
    ClaudeExtractor,
    Extraction,
    ExtractionAborted,
    ReplayExtractor,
    extraction_to_lead,
    parse_results,
)
from leadhunter.models import LeadType

RECORDED = (FIXTURES / "claude_response.json").read_text()


class FakeMessages:
    """Stands in for AsyncAnthropic().messages and records each request."""

    def __init__(self, texts: list[str], stop_reason: str = "end_turn") -> None:
        self.texts = texts
        self.stop_reason = stop_reason
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        text = self.texts[min(len(self.calls), len(self.texts)) - 1]
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            stop_reason=self.stop_reason,
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
        )


def make_extractor(messages: FakeMessages, **llm: Any) -> ClaudeExtractor:
    return ClaudeExtractor(
        LLMSettings(**llm),
        Profile(name="Freelance Python", description="Remote Python contracts."),
        Criteria(min_hourly_rate=75, remote_only=True),
        client=SimpleNamespace(messages=messages),
        today=date(2026, 11, 20),
    )


def hn_leads() -> list:
    return [
        make_raw(url="https://news.ycombinator.com/item?id=90000001", text="SEEKING FREELANCER"),
        make_raw(url="https://news.ycombinator.com/item?id=90000002", text="SEEKING WORK"),
    ]


async def test_extracts_structured_leads_from_recorded_response() -> None:
    messages = FakeMessages([RECORDED])
    extractor = make_extractor(messages)
    leads = await extractor.extract(hn_leads())

    assert len(leads) == 1
    lead = leads[0]
    assert lead.organization == "Example Logistics"
    assert lead.lead_type is LeadType.CONTRACT
    assert lead.pay_hourly_max == 120
    assert lead.tags == ["python", "etl"]
    assert lead.posted_on == date(2026, 11, 19)
    assert lead.raw_fingerprint == hn_leads()[0].fingerprint
    assert extractor.input_tokens == 1200


async def test_request_uses_haiku_structured_output_and_profile() -> None:
    messages = FakeMessages([RECORDED])
    await make_extractor(messages).extract(hn_leads())

    call = messages.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": OUTPUT_SCHEMA}
    assert "Remote Python contracts." in call["system"]
    assert "$75/hour" in call["system"]
    user = call["messages"][0]["content"]
    assert user.startswith("Today is 2026-11-20.")
    # the date lives in the user turn so the system prompt stays cacheable
    assert "2026-11-20" not in call["system"]


async def test_batches_by_configured_size() -> None:
    messages = FakeMessages(['{"results": []}'])
    leads = [make_raw(url=f"https://example.org/{i}") for i in range(5)]
    await make_extractor(messages, batch_size=2).extract(leads)
    assert len(messages.calls) == 3


async def test_refusal_and_truncation_yield_no_leads() -> None:
    for reason in ("refusal", "max_tokens"):
        messages = FakeMessages([RECORDED], stop_reason=reason)
        assert await make_extractor(messages).extract(hn_leads()) == []


def test_parse_results_tolerates_bad_output() -> None:
    leads = hn_leads()
    assert parse_results("not json", leads) == []
    payload = json.loads(RECORDED)
    payload["results"][0]["index"] = 99  # out of range
    payload["results"].append({"index": 0, "confidence": "high"})  # malformed
    assert parse_results(json.dumps(payload), leads) == []


def test_unknown_organization_is_dropped() -> None:
    item = Extraction(is_opportunity=True, title="Writer", organization="Unknown", url="x")
    assert extraction_to_lead(item, make_raw()) is None


def test_confidence_is_clamped() -> None:
    item = Extraction(is_opportunity=True, title="W", organization="Org", confidence=3)
    lead = extraction_to_lead(item, make_raw())
    assert lead is not None and lead.confidence == 1.0
    assert lead.url == make_raw().url  # falls back to the source URL


async def test_replay_extractor_uses_recordings_by_url() -> None:
    recording = json.loads(RECORDED)["results"][0]
    replay = ReplayExtractor({"https://news.ycombinator.com/item?id=90000001": recording})
    leads = await replay.extract(hn_leads())
    assert [lead.organization for lead in leads] == ["Example Logistics"]


async def test_real_sdk_client_round_trip_without_network() -> None:
    """Drive the actual AsyncAnthropic client through a mock transport.

    Catches request-shape mistakes (wrong parameter names, unserializable schema)
    that a hand-written fake would not.
    """
    import httpx2  # the Anthropic SDK's HTTP layer (installed with it)
    from anthropic import AsyncAnthropic

    seen: dict[str, Any] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-5-5",
                "content": [{"type": "text", "text": RECORDED}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 900, "output_tokens": 250},
            },
        )

    sdk = AsyncAnthropic(
        api_key="test-key-not-real",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )
    extractor = ClaudeExtractor(
        LLMSettings(), Profile(), Criteria(), client=sdk, today=date(2026, 11, 20)
    )
    leads = await extractor.extract(hn_leads())

    assert seen["path"] == "/v1/messages"
    assert seen["body"]["model"] == "claude-haiku-5-5"
    assert seen["body"]["output_config"]["effort"] == "low"
    assert seen["body"]["output_config"]["format"]["type"] == "json_schema"
    assert [lead.organization for lead in leads] == ["Example Logistics"]
    assert extractor.output_tokens == 250


def _sdk_returning(status: int) -> Any:
    import httpx2
    from anthropic import AsyncAnthropic

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": "x", "message": "nope"}}
        )

    return AsyncAnthropic(
        api_key="test-key-not-real",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )


@pytest.mark.parametrize("status", [401, 404])
async def test_auth_and_model_errors_abort_the_run(status: int) -> None:
    extractor = ClaudeExtractor(LLMSettings(), Profile(), Criteria(), client=_sdk_returning(status))
    with pytest.raises(ExtractionAborted):
        await extractor.extract(hn_leads())


async def test_server_errors_skip_the_batch() -> None:
    extractor = ClaudeExtractor(LLMSettings(), Profile(), Criteria(), client=_sdk_returning(500))
    assert await extractor.extract(hn_leads()) == []
