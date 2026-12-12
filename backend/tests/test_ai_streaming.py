import json
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from app.ai.client import (
    DAILY_BATCH,
    DAILY_FINAL,
    MAX_RESPONSE_BYTES,
    MAX_STREAM_BYTES,
    PROBE,
    REALTIME,
    AIClient,
    ResponseStream,
    parse_response_stream,
    payload,
)
from app.ai.config import AIConfig, AIError


def config(effort="high", base_url="http://127.0.0.1:9000"):
    return AIConfig(
        protocol="openai_responses", base_url=base_url, model_id="test", reasoning_effort=effort
    )


def result():
    return {
        "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": '{"ok":true}'}]}
        ],
        "usage": {
            "input_tokens": 10,
            "output_tokens": 8,
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }


@pytest.mark.parametrize(
    "budget,tokens,seconds",
    [
        (PROBE, 8192, 180),
        (REALTIME, 4096, 120),
        (DAILY_BATCH, 12288, 240),
        (DAILY_FINAL, 16384, 300),
    ],
)
@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "anthropic_messages"])
async def test_request_budget_by_protocol_and_stage(protocol, budget, tokens, seconds):
    client = AIClient(config().model_copy(update={"protocol": protocol}), "test-key")
    response = {
        "openai_chat": {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]},
        "openai_responses": result(),
        "anthropic_messages": {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "ok"}],
        },
    }[protocol]
    client.request = AsyncMock(return_value=response)
    if budget is PROBE:
        await client.complete("rules", "input")
    else:
        await client.complete("rules", "input", budget=budget)
    request = client.request.call_args.kwargs
    field = "max_output_tokens" if protocol == "openai_responses" else "max_tokens"
    assert request["body"][field] == tokens
    assert request["budget"].seconds == seconds


def frame(event):
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\r\n\r\n").encode()


def finished():
    return frame({"type": "response.completed", "response": result()})


def test_responses_stream_preserves_parameters_and_requires_completion():
    _, body = payload(config(), "rules", "input")
    assert body["stream"] is True
    assert body["store"] is False
    assert body["reasoning"] == {"effort": "high"}
    raw = (
        b': heartbeat\r\n\r\ndata: {"type":"response.output_text.delta",\r\n'
        b'data: "delta":"partial"}\r\n\r\n'
    )
    assert parse_response_stream(config(), raw + finished() + b"data: [DONE]\r\n\r\n") == result()
    with pytest.raises(AIError, match="INCOMPLETE_RESPONSE"):
        parse_response_stream(config(), raw + b"data: [DONE]\r\n\r\n")
    with pytest.raises(AIError, match="INCOMPLETE_RESPONSE"):
        parse_response_stream(config(), finished().removesuffix(b"\r\n"))
    unicode_result = result()
    unicode_result["output"][0]["content"][0]["text"] = "文字\u2028分隔"
    assert (
        parse_response_stream(
            config(), frame({"type": "response.completed", "response": unicode_result})
        )
        == unicode_result
    )


@pytest.mark.parametrize("kind", ["error", "response.failed", "response.incomplete"])
def test_failed_stream_never_returns_partial_or_completed_text(kind):
    with pytest.raises(AIError, match="INCOMPLETE_RESPONSE"):
        parse_response_stream(config(), finished() + frame({"type": kind}))


@pytest.mark.parametrize(
    "event",
    [
        {"type": "response.reasoning_summary_text.delta", "delta": "hidden"},
        {"type": "response.output_item.added", "item": {"type": "reasoning"}},
    ],
)
def test_stream_cannot_hide_reasoning_in_final_response(event):
    with pytest.raises(AIError, match="THINKING_NOT_DISABLED"):
        parse_response_stream(config("off"), frame(event) + finished())


@pytest.mark.parametrize(
    "raw",
    [
        b"data: []\n\n",
        frame({"type": "response.completed", "response": []}),
        finished() + finished(),
    ],
)
def test_malformed_completed_stream(raw):
    with pytest.raises(AIError, match="INVALID_RESPONSE"):
        parse_response_stream(config(), raw)


@pytest.mark.parametrize("ending", [b"\r\n", b"\r", b"\n"])
def test_incremental_stream_splits_every_byte_and_unicode(ending):
    expected = result()
    expected["output"][0]["content"][0]["text"] = "中文\u2028正文"
    raw = frame({"type": "response.completed", "response": expected}).replace(b"\r\n", ending)
    stream = ResponseStream(config())
    for byte in raw:
        stream.feed(bytes([byte]))
    assert stream.finish() == expected


def test_stream_discards_deltas_and_bounds_total_transfer():
    stream = ResponseStream(config())
    delta = frame({"type": "response.output_text.delta", "delta": "x" * 1000})
    for _ in range(MAX_STREAM_BYTES // len(delta)):
        stream.feed(delta)
        assert not stream.pending and not stream.fields and stream.completed is None
    with pytest.raises(AIError, match="RESPONSE_TOO_LARGE"):
        stream.feed(delta)


def test_stream_limits_multiline_event_and_final_result():
    stream = ResponseStream(config())
    line = b"data: " + b"x" * 1000 + b"\n"
    with pytest.raises(AIError, match="RESPONSE_TOO_LARGE"):
        for _ in range(MAX_RESPONSE_BYTES // len(line) + 1):
            stream.feed(line)
    large = result()
    large["output"][0]["content"][0]["text"] = "x" * MAX_RESPONSE_BYTES
    with pytest.raises(AIError, match="RESPONSE_TOO_LARGE"):
        parse_response_stream(config(), frame({"type": "response.completed", "response": large}))


def test_completed_followed_by_truncated_data_fails():
    with pytest.raises(AIError, match="INCOMPLETE_RESPONSE"):
        parse_response_stream(config(), finished() + b'data: {"type":')


@pytest.fixture
async def upstream():
    app = web.Application()
    calls = []

    async def handle(request):
        calls.append(await request.json())
        mode = request.match_info["mode"]
        if mode == "json":
            return web.json_response(result())
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        raw = finished()
        if mode == "partial":
            raw = frame({"type": "response.output_text.delta", "delta": "partial"})
        elif mode == "large":
            raw = b":" + b"x" * MAX_RESPONSE_BYTES + b"\n\n"
        elif mode == "many":
            delta = frame({"type": "response.output_text.delta", "delta": "x" * 1000})
            for _ in range(MAX_RESPONSE_BYTES // len(delta) + 1):
                await response.write(delta)
        elif mode == "invalid":
            raw = b"data: {bad}\n\n"
        # 拆开UTF-8字符、JSON和SSE字段，证明不依赖网络分块边界。
        prefix = frame({"type": "response.output_text.delta", "delta": "中文"})
        for chunk in (prefix[:11], prefix[11:55], prefix[55:], raw[:23], raw[23:]):
            await response.write(chunk)
        await response.write_eof()
        return response

    app.router.add_post("/{mode}/responses", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    try:
        yield f"http://127.0.0.1:{port}", calls
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("mode", ["stream", "json", "many"])
async def test_complete_accepts_final_response_and_usage(upstream, mode):
    url, calls = upstream
    completion = await AIClient(config(base_url=f"{url}/{mode}"), "test-key").complete(
        "rules", "input"
    )
    assert completion.text == '{"ok":true}'
    assert completion.usage == {"input_tokens": 10, "output_tokens": 8, "reasoning_tokens": 0}
    assert calls[0]["stream"] is True
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("partial", "INCOMPLETE_RESPONSE"),
        ("large", "RESPONSE_TOO_LARGE"),
        ("invalid", "INVALID_RESPONSE"),
    ],
)
async def test_stream_transport_limits_and_does_not_retry(upstream, mode, error):
    url, calls = upstream
    with pytest.raises(AIError, match=error):
        await AIClient(config(base_url=f"{url}/{mode}"), "test-key").complete("rules", "input")
    assert len(calls) == 1
