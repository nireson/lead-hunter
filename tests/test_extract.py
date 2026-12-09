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
    OpenAICompatExtractor,
    ReplayExtractor,
    extraction_to_lead,
    normalize_pay,
    parse_results,
)
from leadhunter.extract import make_extractor as make_llm_extractor
from leadhunter.models import Lead, LeadType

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
    # pay and remote thresholds are applied in code, so they stay out of the prompt
    assert "$75" not in call["system"]
    user = call["messages"][0]["content"]
    assert user.startswith("Today is 2026-11-20.")
    # the date lives in the user turn so the system prompt stays cacheable
    assert "2026-11-20" not in call["system"]


async def test_batches_by_configured_size() -> None:
    messages = FakeMessages(['{"results": []}'])
    leads = [make_raw(url=f"https://example.org/{i}") for i in range(5)]
    await make_extractor(messages, batch_size=2).extract(leads)
    assert len(messages.calls) == 3


async def test_refusal_and_truncation_are_failures_not_silent_drops() -> None:
    for reason in ("refusal", "max_tokens"):
        messages = FakeMessages([RECORDED], stop_reason=reason)
        extractor = make_extractor(messages, batch_size=1)
        assert await extractor.extract(hn_leads()[:1]) == []
        assert len(extractor.failures) == 1
        assert extractor.processed == []  # so the seen cache retries them next run


async def test_truncated_batch_is_split_and_retried() -> None:
    one = json.loads(RECORDED)
    one["results"] = one["results"][:1]

    class Truncating(FakeMessages):
        async def create(self, **kwargs: Any) -> SimpleNamespace:
            reply = await super().create(**kwargs)
            if "Describe these 2 items" in kwargs["messages"][0]["content"]:
                reply.stop_reason = "max_tokens"
            return reply

    messages = Truncating([json.dumps(one)])
    extractor = make_extractor(messages)
    leads = await extractor.extract(hn_leads())
    assert len(messages.calls) == 3  # the pair, then each half
    assert len(extractor.processed) == 2
    assert extractor.failures == []
    assert len(leads) == 2


def test_parse_results_tolerates_bad_output() -> None:
    leads = hn_leads()
    assert parse_results("not json", leads).valid is False
    payload = json.loads(RECORDED)
    payload["results"][0]["index"] = 99  # out of range
    payload["results"].append({"index": 0, "confidence": "high"})  # malformed
    parsed = parse_results(json.dumps(payload), leads)
    assert parsed.leads == []
    reasons = {r.reason for r in parsed.rejected}
    assert "the model returned no result for this item" in reasons


def test_roundup_post_can_yield_several_leads() -> None:
    first = json.loads(RECORDED)["results"][0]
    second = dict(first, title="Second call", organization="Other Org", url="https://o.example/x")
    parsed = parse_results(json.dumps({"results": [first, second]}), hn_leads()[:1])
    assert [lead.organization for lead in parsed.leads] == ["Example Logistics", "Other Org"]


def test_unknown_organization_is_kept_and_labeled() -> None:
    item = Extraction(is_opportunity=True, title="Writer", organization="Unknown", url="x")
    result = extraction_to_lead(item, make_raw())
    assert isinstance(result, Lead)
    assert result.organization == "(not named in post)"


def test_confidence_is_clamped() -> None:
    item = Extraction(is_opportunity=True, title="W", organization="Org", confidence=3)
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead) and lead.confidence == 1.0
    assert lead.url == make_raw().url  # falls back to the source URL


@pytest.mark.parametrize(
    ("unit", "low", "high", "extra", "expected", "estimated"),
    [
        ("year", 95000, 120000, {}, (45.67, 57.69), False),
        ("month", 5000, 9500, {}, (28.85, 54.81), False),
        ("day", 400, 400, {}, (50.0, 50.0), False),
        ("hour", 90, 120, {}, (90.0, 120.0), False),
        ("word", 1.5, 1.5, {"est_words_per_piece": 2000, "est_hours_per_piece": 36},
         (83.33, 83.33), True),
        ("piece", 600, 600, {"est_hours_per_piece": 8}, (75.0, 75.0), True),
    ],
)  # fmt: skip
def test_pay_is_converted_in_code(
    unit: str, low: float, high: float, extra: dict, expected: tuple, estimated: bool
) -> None:
    item = Extraction(
        is_opportunity=True,
        title="Job",
        organization="Org",
        pay_text="as stated",
        pay_min=low,
        pay_max=high,
        pay_unit=unit,
        **extra,
    )
    pay = normalize_pay(item)
    assert pay.stated
    assert (round(pay.hourly_min or 0, 2), round(pay.hourly_max or 0, 2)) == expected
    assert pay.estimated is estimated


def test_per_piece_pay_without_hours_uses_labeled_default() -> None:
    item = Extraction(is_opportunity=True, pay_min=1.5, pay_max=1.5, pay_unit="word")
    pay = normalize_pay(item)
    assert pay.estimated and pay.hourly_min == 1.5 * 1000 / 10  # 1,000 words at 100 words/h
    assert pay.basis is not None and "default estimate" in pay.basis


def test_model_hour_guess_cannot_make_per_word_pay_implausibly_fast() -> None:
    # qwen3.5:9b said a 2,000-word reported feature takes 8 hours: $375/hr.
    item = Extraction(
        is_opportunity=True,
        pay_min=1.5,
        pay_max=1.5,
        pay_unit="word",
        est_words_per_piece=2000,
        est_hours_per_piece=8,
    )
    pay = normalize_pay(item)
    assert pay.hourly_max == 150.0  # 2,000 words / 100 words per hour = 20 h
    assert pay.basis == "per word x ~2,000 words / ~20 h (estimate raised to at least 100 words/h)"


def test_per_piece_pay_has_a_floor_and_flags_outliers() -> None:
    item = Extraction(
        is_opportunity=True,
        lead_type="call_for_pitches",
        pay_min=2000,
        pay_max=2000,
        pay_unit="piece",
        est_hours_per_piece=2,
    )
    pay = normalize_pay(item)
    assert pay.hourly_max == 500.0  # 4 h floor
    assert pay.basis is not None
    assert "at least 4 h" in pay.basis and "unusually high" in pay.basis


def test_model_hours_above_the_floor_are_kept() -> None:
    item = Extraction(
        is_opportunity=True,
        pay_min=0.4,
        pay_max=0.4,
        pay_unit="word",
        est_words_per_piece=1000,
        est_hours_per_piece=12,
    )
    pay = normalize_pay(item)
    assert round(pay.hourly_max or 0, 2) == 33.33
    assert pay.basis is not None and pay.basis.endswith("(estimate)")


@pytest.mark.parametrize(
    ("text", "unit", "expected"),
    [
        # The live agency run: a salaried role the model called a contract.
        ("Via Agentic | AI Engineer (Forward Deployed) | Hybrid NYC | $120k-$190k + health, "
         "401(k)", "year", LeadType.FULLTIME),
        ("Senior Full Stack Engineer | Remote | Full-time", "unknown", LeadType.FULLTIME),
        ("Hiring a contract Python dev, 3 months, $100/hr", "hour", LeadType.CONTRACT),
        ("Full-time or contract, $150k or $90/hr", "year", LeadType.CONTRACT),
        ("Need help building a Zapier workflow", "unknown", LeadType.CONTRACT),
        # The search term put "contractor" in the body; the header says full-time.
        ("Intrinio | Senior Full Stack Engineer | Remote | Full-time\nWe also work with "
         "contractors.", "unknown", LeadType.FULLTIME),
    ],
)  # fmt: skip
def test_staff_jobs_labeled_contract_are_corrected(
    text: str, unit: str, expected: LeadType
) -> None:
    item = Extraction(
        is_opportunity=True, title="Engineer", organization="Org", lead_type="contract",
        pay_unit=unit, pay_min=100 if unit != "unknown" else None,
    )  # fmt: skip
    lead = extraction_to_lead(item, make_raw(text=text))
    assert isinstance(lead, Lead)
    assert lead.lead_type is expected
    if expected is LeadType.FULLTIME:
        assert lead.match_reason is not None and "staff job" in lead.match_reason


def test_grant_award_is_not_turned_into_an_hourly_rate() -> None:
    item = Extraction(
        is_opportunity=True, lead_type="grant", pay_min=25000, pay_max=150000, pay_unit="piece"
    )
    pay = normalize_pay(item)
    assert pay.stated and pay.hourly_max is None
    assert pay.basis == "award or contract value; no hourly rate"


def test_pay_in_other_currency_is_not_converted() -> None:
    item = Extraction(
        is_opportunity=True, pay_min=50000, pay_max=60000, pay_unit="year", pay_currency="EUR"
    )
    pay = normalize_pay(item)
    assert pay.stated and pay.hourly_min is None
    assert pay.basis == "EUR; not converted"


def test_no_pay_means_no_pay_text() -> None:
    item = Extraction(is_opportunity=True, title="J", organization="O", pay_text="Not stated")
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead)
    assert lead.pay_stated is False and lead.pay_text is None


def test_no_api_key_env_leaves_credentials_to_the_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """No api_key= is passed unless llm.api_key_env names a variable."""
    import anthropic

    seen: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", FakeClient)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env-not-real")
    ClaudeExtractor(LLMSettings(), Profile(), Criteria())
    assert seen == {}  # the SDK reads ANTHROPIC_API_KEY or the `ant` login itself

    monkeypatch.setenv("MY_KEY", " custom-not-real ")
    ClaudeExtractor(LLMSettings(api_key_env="MY_KEY"), Profile(), Criteria())
    assert seen == {"api_key": "custom-not-real"}


def test_named_api_key_env_that_is_unset_is_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MY_KEY", raising=False)
    with pytest.raises(ExtractionAborted, match="MY_KEY is not set"):
        ClaudeExtractor(LLMSettings(api_key_env="MY_KEY"), Profile(), Criteria())


class _NoCredsMessages:
    async def create(self, **kwargs: Any) -> Any:
        raise TypeError("Could not resolve authentication method. Expected one of api_key ...")

    count_tokens = create


class _NoCredsClient:
    messages = _NoCredsMessages()


async def test_sdk_credential_error_shows_how_to_sign_in() -> None:
    extractor = ClaudeExtractor(LLMSettings(), Profile(), Criteria(), client=_NoCredsClient())
    with pytest.raises(ExtractionAborted, match="ANTHROPIC_API_KEY or run 'ant auth login'"):
        await extractor.preflight()
    with pytest.raises(ExtractionAborted, match="ant auth login"):
        await extractor.extract(hn_leads())


class _ExpiredLoginMessages:
    async def create(self, **kwargs: Any) -> Any:
        from anthropic.lib.credentials._workload import WorkloadIdentityError

        raise WorkloadIdentityError("user_oauth refresh failed (HTTP 400): refresh token expired")

    count_tokens = create


class _ExpiredLoginClient:
    messages = _ExpiredLoginMessages()


async def test_expired_login_shows_how_to_sign_in_again() -> None:
    extractor = ClaudeExtractor(LLMSettings(), Profile(), Criteria(), client=_ExpiredLoginClient())
    with pytest.raises(ExtractionAborted, match="sign-in may have expired"):
        await extractor.preflight()
    with pytest.raises(ExtractionAborted, match="ant auth login"):
        await extractor.extract(hn_leads())


def test_expired_login_at_client_construction_is_friendly(monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic
    from anthropic.lib.credentials._workload import WorkloadIdentityError

    def boom(self: object, **kw: object) -> None:
        raise WorkloadIdentityError("refresh failed")

    monkeypatch.setattr(anthropic.AsyncAnthropic, "__init__", boom)
    with pytest.raises(ExtractionAborted, match="ant auth login"):
        ClaudeExtractor(LLMSettings(), Profile(), Criteria())


async def test_unrelated_type_error_is_not_swallowed() -> None:
    class Boom:
        class messages:
            @staticmethod
            async def create(**kwargs: Any) -> Any:
                raise TypeError("something else")

    extractor = ClaudeExtractor(LLMSettings(), Profile(), Criteria(), client=Boom())
    with pytest.raises(TypeError, match="something else"):
        await extractor.extract(hn_leads())


def _openai_reply(content: str, finish: str = "stop") -> dict[str, Any]:
    return {
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": finish}
        ],
        "usage": {"prompt_tokens": 700, "completion_tokens": 200},
    }


async def test_openai_compatible_backend_round_trip() -> None:
    import httpx

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=_openai_reply(RECORDED))

    settings = LLMSettings(
        provider="openai",
        model="qwen3.5:9b",
        base_url="http://localhost:11434/v1/",
        reasoning_effort="none",
    )
    extractor = make_llm_extractor(settings, Profile(), Criteria(), today=date(2026, 11, 20))
    assert isinstance(extractor, OpenAICompatExtractor)
    extractor.transport = httpx.MockTransport(handler)
    leads = await extractor.extract(hn_leads())

    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    assert seen["auth"] is None  # Ollama needs no key
    body = seen["body"]
    assert body["model"] == "qwen3.5:9b"
    assert body["reasoning_effort"] == "none"
    assert body["response_format"]["json_schema"]["schema"] == OUTPUT_SCHEMA
    assert [lead.organization for lead in leads] == ["Example Logistics"]
    assert extractor.input_tokens == 700


async def test_openai_compatible_unknown_model_aborts() -> None:
    import httpx

    settings = LLMSettings(provider="openai", model="nope", base_url="http://localhost:1/v1")
    extractor = OpenAICompatExtractor(
        settings,
        Profile(),
        transport=httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "x"})),
    )
    with pytest.raises(ExtractionAborted, match="ollama pull nope"):
        await extractor.extract(hn_leads())


async def test_openai_compatible_server_error_is_recorded() -> None:
    import httpx

    settings = LLMSettings(provider="openai", model="m", base_url="http://localhost:1/v1")
    extractor = OpenAICompatExtractor(
        settings,
        Profile(),
        transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")),
    )
    assert await extractor.extract(hn_leads()) == []
    assert extractor.failures and "HTTP 500" in extractor.failures[0]
    assert extractor.processed == []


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
    assert extractor.usage_log == [
        {
            "input_tokens": 900,
            "output_tokens": 250,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
    ]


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


@pytest.mark.parametrize("org", ["Unnamed Organization", "Respected University (Unnamed)", "N/A"])
def test_placeholder_organizations_are_not_shown_as_names(org: str) -> None:
    item = Extraction(is_opportunity=True, title="Grant", organization=org)
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead) and lead.organization == "(not named in post)"


def test_relative_urls_fall_back_to_source() -> None:
    item = Extraction(is_opportunity=True, title="J", organization="O", url="/jobs/1", apply_url="")
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead)
    assert lead.best_url == make_raw().url


async def test_invalid_json_is_retried_once_before_the_batch_fails() -> None:
    import httpx

    replies = ["{not json", RECORDED]
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=_openai_reply(replies[len(calls) - 1]))

    settings = LLMSettings(provider="openai", model="m", base_url="http://localhost:1/v1")
    extractor = OpenAICompatExtractor(settings, Profile(), transport=httpx.MockTransport(handler))
    leads = await extractor.extract(hn_leads())
    assert len(calls) == 2
    assert [lead.organization for lead in leads] == ["Example Logistics"]
    assert extractor.failures == []

    always_bad = OpenAICompatExtractor(
        settings,
        Profile(),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=_openai_reply("{"))),
    )
    assert await always_bad.extract(hn_leads()) == []
    assert len(always_bad.failures) == 1 and "invalid JSON twice" in always_bad.failures[0]
