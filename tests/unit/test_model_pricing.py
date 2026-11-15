"""MODEL_PRICING parsing, startup validation and cost calculation.

Covers the three states that matter for accounting: no pricing
configured for a model (recorded as unpriced, never as a guessed
price), pricing configured, and a malformed configuration (refused at
startup instead of silently zeroing every cost).
"""
import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core import config as config_module
from app.core.config import (
    ensure_valid_runtime_config,
    get_settings,
    parse_model_pricing,
)
from app.domain.usages.models import UsageRecord
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.user_repository import UserRepository
from app.services import usage_service as usage_service_module
from app.services.usage_service import UsageService, compute_cost_usd

DEEPSEEK = "deepseek/deepseek-chat"
PRICING_JSON = json.dumps(
    {
        DEEPSEEK: {"input_per_token": 0.0000002574, "output_per_token": 0.0000010287},
        "vendor/free-model:free": {"input_per_token": 0, "output_per_token": 0},
    }
)
DEEPSEEK_PRICE = {
    "input_per_token": Decimal("0.0000002574"),
    "output_per_token": Decimal("0.0000010287"),
}


def _settings(model_pricing: str):
    return get_settings().model_copy(update={"model_pricing": model_pricing})


# ---- parsing -------------------------------------------------------------


@pytest.mark.parametrize("raw", ["", "   ", "{}"])
def test_missing_pricing_parses_to_no_models(raw):
    assert parse_model_pricing(raw) == {}
    assert _settings(raw).model_pricing_for(DEEPSEEK) is None


def test_configured_pricing_is_parsed_exactly():
    pricing = parse_model_pricing(PRICING_JSON)
    # Exact decimals, not binary floats.
    assert pricing[DEEPSEEK] == DEEPSEEK_PRICE
    assert pricing["vendor/free-model:free"] == {
        "input_per_token": Decimal(0),
        "output_per_token": Decimal(0),
    }


def test_lookup_is_by_exact_model_id():
    settings = _settings(PRICING_JSON)
    assert settings.model_pricing_for(DEEPSEEK) == DEEPSEEK_PRICE
    assert settings.model_pricing_for("deepseek/deepseek-chat-v3.1") is None
    assert settings.model_pricing_for("") is None


@pytest.mark.parametrize(
    "raw, fragment",
    [
        ("{not json", "not valid JSON"),
        ("[]", "JSON object"),
        ('"x"', "JSON object"),
        ('{"m": 1}', "must be a JSON object"),
        ('{"": {"input_per_token": 1, "output_per_token": 1}}', "empty model id"),
        ('{"m": {"input_per_token": 0.1}}', "output_per_token is required"),
        ('{"m": {"output_per_token": 0.1}}', "input_per_token is required"),
        ('{"m": {"input_per_token": "0.1", "output_per_token": 0.1}}', "must be a number"),
        ('{"m": {"input_per_token": true, "output_per_token": 0.1}}', "must be a number"),
        ('{"m": {"input_per_token": null, "output_per_token": 0.1}}', "must be a number"),
        ('{"m": {"input_per_token": -0.1, "output_per_token": 0.1}}', ">= 0"),
        ('{"m": {"input_per_token": NaN, "output_per_token": 0.1}}', "must be a number"),
    ],
)
def test_malformed_pricing_is_rejected(raw, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_model_pricing(raw)


def test_malformed_pricing_stops_startup_without_echoing_the_value():
    bad = '{"secret-model": {"input_per_token": "12345.678", "output_per_token": 1}}'
    with pytest.raises(RuntimeError) as excinfo:
        ensure_valid_runtime_config(_settings(bad))
    message = str(excinfo.value)
    assert "MODEL_PRICING" in message
    assert "12345.678" not in message


def test_get_settings_validates_pricing_at_the_real_entry_point(monkeypatch):
    monkeypatch.setenv("MODEL_PRICING", "{broken")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="MODEL_PRICING"):
            get_settings()
    finally:
        monkeypatch.delenv("MODEL_PRICING")
        get_settings.cache_clear()
        get_settings()


# ---- cost calculation ----------------------------------------------------


def test_cost_without_pricing_is_zero():
    assert compute_cost_usd(1000, 500, None) == "0.000000"


@pytest.mark.parametrize(
    "input_tokens, output_tokens, expected",
    [
        (0, 0, "0.000000"),
        # 1000 * 0.0000002574 + 500 * 0.0000010287 = 0.00077175
        (1000, 500, "0.000772"),
        # 4210 * 0.0000002574 + 1800 * 0.0000010287 = 0.002935314
        (4210, 1800, "0.002935"),
        # 1 * 0.0000002574 = 0.0000002574 -> below a micro-dollar
        (1, 0, "0.000000"),
        # 1_000_000 in + 1_000_000 out = 0.2574 + 1.0287
        (1_000_000, 1_000_000, "1.286100"),
    ],
)
def test_cost_with_configured_pricing(input_tokens, output_tokens, expected):
    assert compute_cost_usd(input_tokens, output_tokens, DEEPSEEK_PRICE) == expected


def test_cost_rounds_half_up_at_the_micro_dollar():
    price = {"input_per_token": Decimal("0.0000005"), "output_per_token": Decimal(0)}
    assert compute_cost_usd(1, 0, price) == "0.000001"  # 0.0000005 -> up
    assert compute_cost_usd(3, 0, price) == "0.000002"  # 0.0000015 -> up


def test_cost_is_exact_where_float_arithmetic_is_not():
    price = {"input_per_token": Decimal("0.1"), "output_per_token": Decimal("0.2")}
    assert compute_cost_usd(1, 1, price) == "0.300000"
    assert 1 * 0.1 + 1 * 0.2 != 0.3  # the float sum this replaces


def test_cost_for_an_explicitly_free_model_is_zero():
    free = parse_model_pricing(PRICING_JSON)["vendor/free-model:free"]
    assert compute_cost_usd(50_000, 50_000, free) == "0.000000"


# ---- persistence ---------------------------------------------------------


async def _owner(session):
    user = await UserRepository(session).create("pricing_user", "hash")
    conversation = await ConversationRepository(session).create(user.id)
    return user, conversation


def _use_pricing(monkeypatch, raw: str) -> None:
    settings = _settings(raw)
    monkeypatch.setattr(usage_service_module, "get_settings", lambda: settings)


@pytest.mark.asyncio
async def test_usage_for_an_unpriced_model_is_recorded_as_unconfigured(
    db_session, monkeypatch, caplog
):
    _use_pricing(monkeypatch, "{}")
    user, conversation = await _owner(db_session)

    with caplog.at_level("WARNING"):
        record = await UsageService(db_session).record_usage(
            user_id=user.id, conversation_id=conversation.id, message_id=None,
            model_id=DEEPSEEK, agent_id="general_agent",
            input_tokens=1000, output_tokens=500, total_tokens=1500,
        )

    assert record.cost_usd == "0.000000"
    assert record.record_metadata == {"pricing_status": "unconfigured"}
    # Tokens are still accounted for; only the price is unknown.
    assert (record.input_tokens, record.output_tokens, record.total_tokens) == (1000, 500, 1500)
    assert "usage_pricing_unconfigured" in caplog.text


@pytest.mark.asyncio
async def test_usage_for_a_priced_model_stores_cost_and_a_price_snapshot(
    db_session, monkeypatch
):
    _use_pricing(monkeypatch, PRICING_JSON)
    user, conversation = await _owner(db_session)
    service = UsageService(db_session)

    await service.record_usage(
        user_id=user.id, conversation_id=conversation.id, message_id=None,
        model_id=DEEPSEEK, agent_id=None,
        input_tokens=1000, output_tokens=500, total_tokens=1500,
    )
    await service.record_usage(
        user_id=user.id, conversation_id=conversation.id, message_id=None,
        model_id=DEEPSEEK, agent_id=None,
        input_tokens=4210, output_tokens=1800, total_tokens=6010,
    )

    rows = (
        await db_session.execute(
            select(UsageRecord).where(UsageRecord.user_id == user.id).order_by(UsageRecord.id)
        )
    ).scalars().all()
    assert [r.cost_usd for r in rows] == ["0.000772", "0.002935"]
    assert rows[0].record_metadata == {
        "pricing_status": "configured",
        "input_per_token": "0.0000002574",
        "output_per_token": "0.0000010287",
    }

    summary = await service.get_summary(user.id)
    assert summary.total_messages == 2
    assert summary.total_tokens == 7510
    assert summary.total_cost_usd == "0.003707"


def test_config_module_documents_no_default_prices():
    """No price is baked into the code: the default configuration prices
    nothing, so an unconfigured deployment reports unpriced usage."""
    assert config_module.Settings.model_fields["model_pricing"].default == "{}"
