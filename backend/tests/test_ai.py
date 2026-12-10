import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr, ValidationError

from app.ai.client import AIClient, Completion, parse, payload
from app.ai.config import AIConfig, AIError, CredentialStore
from app.api.errors import ApiError


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://api.anthropic.com", "/v1/messages"),
        ("https://gateway.example/v1", "/messages"),
    ],
)
def test_anthropic_base_url_has_exactly_one_v1(base_url, expected):
    config = AIConfig(protocol="anthropic_messages", base_url=base_url, model_id="claude-test")
    client = AIClient(config, "key")
    path, body = payload(config, "rules", "input")
    assert client.api_path(path) == expected
    assert client.api_path("/models") == expected.removesuffix("messages") + "models"
    assert body["thinking"] == {"type": "disabled"}
    assert "output_config" not in body


def test_anthropic_adaptive_effort_payload():
    config = AIConfig(
        protocol="anthropic_messages",
        base_url="https://gateway.example/v1",
        model_id="claude-test",
        reasoning_effort="high",
    )
    _, body = payload(config, "rules", "input")
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "high"}


def test_openai_effort_payloads():
    responses = AIConfig(
        protocol="openai_responses",
        base_url="https://gateway.example/v1",
        model_id="reasoner",
        reasoning_effort="high",
    )
    path, body = payload(responses, "rules", "input")
    assert path == "/responses"
    assert body["reasoning"] == {"effort": "high"}
    assert body["store"] is False
    chat = AIConfig(
        protocol="openai_chat",
        base_url="https://gateway.example/v1",
        model_id="chat",
        reasoning_effort="off",
    )
    _, body = payload(chat, "rules", "input")
    assert body["reasoning_effort"] == "none"


def test_off_rejects_visible_and_provider_usage_reasoning():
    cases = [
        {"choices": [{"finish_reason": "stop", "message": {"content": "<think>hidden</think>{}"}}]},
        {
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 1}},
        },
    ]
    for data in cases:
        config = AIConfig(
            protocol="openai_chat", base_url="https://gateway.example/v1", model_id="chat"
        )
        with pytest.raises(AIError, match="THINKING_NOT_DISABLED"):
            parse(config, data)


def test_anthropic_direct_thinking_usage_is_not_ignored():
    config = AIConfig(
        protocol="anthropic_messages", base_url="https://api.anthropic.com", model_id="claude"
    )
    data = {
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": "{}"}],
        "usage": {"output_tokens": 8, "thinking_tokens": 1},
    }
    with pytest.raises(AIError, match="THINKING_NOT_DISABLED"):
        parse(config, data)


def test_anthropic_thinking_usage_must_be_valid():
    config = AIConfig(
        protocol="anthropic_messages", base_url="https://api.anthropic.com", model_id="claude"
    )
    for count in (True, -1, "0"):
        data = {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "{}"}],
            "usage": {"thinking_tokens": count},
        }
        with pytest.raises(AIError, match="INVALID_REASONING_USAGE"):
            parse(config, data)


def test_anthropic_thinking_blocks_are_rejected():
    config = AIConfig(
        protocol="anthropic_messages", base_url="https://api.anthropic.com", model_id="claude"
    )
    data = {
        "stop_reason": "end_turn",
        "content": [
            {"type": "thinking", "thinking": "trace", "signature": "sig"},
            {"type": "text", "text": "{}"},
        ],
    }
    with pytest.raises(AIError, match="THINKING_NOT_DISABLED"):
        parse(config, data)


def test_qwen_is_only_allowed_with_chat_and_off():
    with pytest.raises(ValidationError):
        AIConfig(
            protocol="openai_chat",
            base_url="https://gateway.example/v1",
            model_id="qwen3.5:2b-q4_K_M",
            reasoning_effort="low",
        )
    with pytest.raises(ValidationError):
        AIConfig(
            protocol="openai_responses",
            base_url="https://gateway.example/v1",
            model_id="qwen3.5:2b-q4_K_M",
            reasoning_effort="off",
        )


async def test_qwen_probe_requires_explicit_zero_usage():
    config = AIConfig(
        protocol="openai_chat",
        base_url="http://127.0.0.1:9000/v1",
        model_id="qwen3.5:2b-q4_K_M",
    )
    client = AIClient(config, "key")
    client.models = AsyncMock(return_value=[{"id": config.model_id}])
    client.complete = AsyncMock(return_value=Completion('{"ok":true}', {}, False))
    with pytest.raises(AIError, match="QWEN_OFF_UNVERIFIED"):
        await client.probe()
    client.complete = AsyncMock(
        return_value=Completion('{"ok":true}', {"reasoning_tokens": 0}, False)
    )
    assert await client.probe() == {"reasoning_tokens": 0}


def test_daily_batch_rejects_lossy_single_input():
    from app.ai.service import batches

    with pytest.raises(AIError, match="SINGLE_INPUT_TOO_LARGE"):
        batches([{"analysis_ids": ["id"], "text": "x" * 100}], 20)


def test_master_key_required_for_encryption_and_cipher_is_purpose_bound():
    missing = CredentialStore(SimpleNamespace(settings=SimpleNamespace(ai_master_key=None)))
    with pytest.raises(ApiError, match="AI_MASTER_KEY"):
        missing.encrypt("secret", "realtime")

    settings = SimpleNamespace(ai_master_key=SecretStr(base64.b64encode(b"k" * 32).decode()))
    store = CredentialStore(SimpleNamespace(settings=settings))
    ciphertext = store.encrypt("secret-upstream-key", "realtime")
    assert store.decrypt({"key_ciphertext": ciphertext}, "realtime") == "secret-upstream-key"
    with pytest.raises(ApiError, match="解密失败"):
        store.decrypt({"key_ciphertext": ciphertext}, "daily")


def test_anthropic_xhigh_is_not_silently_mapped():
    with pytest.raises(ValidationError):
        AIConfig(
            protocol="anthropic_messages",
            base_url="https://api.anthropic.com",
            model_id="claude",
            reasoning_effort="xhigh",
        )
    config = AIConfig(
        protocol="anthropic_messages",
        base_url="https://api.anthropic.com",
        model_id="claude",
        reasoning_effort="max",
    )
    _, body = payload(config, "rules", "input")
    assert body["output_config"] == {"effort": "max"}


def test_ai_auth_headers_by_protocol():
    anthropic = AIConfig(
        protocol="anthropic_messages", base_url="https://api.anthropic.com", model_id="claude"
    )
    assert AIClient(anthropic, "key").headers() == {
        "x-api-key": "key",
        "anthropic-version": "2023-06-01",
    }
    chat = AIConfig(protocol="openai_chat", base_url="https://api.example/v1", model_id="chat")
    assert AIClient(chat, "key").headers() == {"Authorization": "Bearer key"}
