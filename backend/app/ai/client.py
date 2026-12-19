import json
import re
from dataclasses import dataclass

import aiohttp

from app.ai.config import AIConfig, AIError

MAX_INPUT_CHARS = 60000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# SSE重复携带事件字段，线上的总传输预算与单事件/最终结果大小分开。
MAX_STREAM_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class RequestBudget:
    tokens: int
    seconds: int


PROBE = RequestBudget(8192, 180)
REALTIME = RequestBudget(4096, 120)
DAILY_BATCH = RequestBudget(12288, 240)
DAILY_FINAL = RequestBudget(16384, 300)


@dataclass(frozen=True)
class Completion:
    text: str
    usage: dict
    reasoning_seen: bool


def payload(
    config: AIConfig, system: str, user: str, *, budget: RequestBudget = PROBE
) -> tuple[str, dict]:
    if len(system) + len(user) > MAX_INPUT_CHARS:
        raise AIError("INPUT_TOO_LARGE")
    effort = "none" if config.reasoning_effort == "off" else config.reasoning_effort
    common = {"model": config.model_id, "stream": False}
    if config.protocol == "openai_responses":
        return "/responses", {
            **common,
            "stream": True,
            "store": False,
            "instructions": system,
            "input": [{"role": "user", "content": user}],
            "max_output_tokens": budget.tokens,
            "reasoning": {"effort": effort},
        }
    messages = [{"role": "user", "content": user}]
    if config.protocol == "openai_chat":
        return "/chat/completions", {
            **common,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": budget.tokens,
            "reasoning_effort": effort,
        }
    thinking = {"type": "disabled"} if effort == "none" else {"type": "adaptive"}
    data = {
        **common,
        "system": system,
        "messages": messages,
        "max_tokens": budget.tokens,
        "thinking": thinking,
    }
    if effort != "none":
        data["output_config"] = {"effort": effort}
    return "/messages", data


def parse(config: AIConfig, data: dict) -> Completion:
    usage = data.get("usage", {})
    # 只保留数值用量，不保存 request/response、思维链或上游任意字段。
    clean = {}
    for name in ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens"):
        value = usage.get(name)
        if type(value) is int and value >= 0:
            clean[name] = value
    detail = usage.get("completion_tokens_details", usage.get("output_tokens_details", {}))
    count = usage.get("reasoning_tokens", usage.get("thinking_tokens"))
    if count is None and isinstance(detail, dict):
        count = detail.get("reasoning_tokens", detail.get("thinking_tokens"))
    if count is not None and (type(count) is not int or count < 0):
        raise AIError("INVALID_REASONING_USAGE")
    if count is not None:
        clean["reasoning_tokens"] = count
    reasoning = bool(count)
    if config.protocol == "openai_chat":
        choices = data.get("choices", [])
        if len(choices) != 1 or choices[0].get("finish_reason") != "stop":
            raise AIError("INCOMPLETE_RESPONSE")
        message = choices[0]["message"]
        if message.get("tool_calls") or message.get("refusal"):
            raise AIError("UNEXPECTED_MODEL_ACTION")
        text = message.get("content")
        reasoning |= bool(message.get("reasoning_content") or message.get("reasoning"))
    elif config.protocol == "openai_responses":
        if data.get("status") != "completed" or data.get("error"):
            raise AIError("INCOMPLETE_RESPONSE")
        texts = []
        for item in data.get("output", []):
            if item["type"] == "reasoning":
                reasoning = True
            elif item["type"] == "message":
                for part in item["content"]:
                    if part["type"] != "output_text":
                        raise AIError("UNEXPECTED_MODEL_ACTION")
                    texts.append(part["text"])
            else:
                raise AIError("UNEXPECTED_MODEL_ACTION")
        text = "".join(texts)
    else:
        if data.get("stop_reason") != "end_turn":
            raise AIError("INCOMPLETE_RESPONSE")
        texts = []
        for part in data.get("content", []):
            if part["type"] in ("thinking", "redacted_thinking"):
                reasoning = True
            elif part["type"] == "text":
                texts.append(part["text"])
            else:
                raise AIError("UNEXPECTED_MODEL_ACTION")
        text = "".join(texts)
    if not isinstance(text, str) or not text.strip():
        raise AIError("EMPTY_RESPONSE")
    reasoning |= "<think>" in text.lower() or "</think>" in text.lower()
    if config.reasoning_effort == "off" and reasoning:
        raise AIError("THINKING_NOT_DISABLED")
    return Completion(text, clean, reasoning)


class ResponseStream:
    """逐事件消费SSE，仅保存完成结果，不累计delta或思考文本。"""

    def __init__(self, config: AIConfig):
        self.config = config
        self.pending = b""
        self.fields = []
        self.event_size = 0
        self.total = 0
        self.completed = None

    def feed(self, chunk: bytes, *, final=False):
        self.total += len(chunk)
        if self.total > MAX_STREAM_BYTES:
            raise AIError("RESPONSE_TOO_LARGE")
        raw = self.pending + chunk
        start = 0
        for match in re.finditer(rb"\r\n|\r|\n", raw):
            # 块尾CR可能是下一块CRLF的前半部分。
            if not final and match.group() == b"\r" and match.end() == len(raw):
                break
            line = raw[start : match.start()]
            self.event_size += match.end() - start
            if self.event_size > MAX_RESPONSE_BYTES:
                raise AIError("RESPONSE_TOO_LARGE")
            start = match.end()
            if line:
                if line.startswith(b"data:"):
                    self.fields.append(line[5:].removeprefix(b" ").decode("utf-8"))
            else:
                self.event_size = 0
                if self.fields:
                    value, self.fields = "\n".join(self.fields), []
                    self.event(value)
        self.pending = raw[start:]
        if self.event_size + len(self.pending) > MAX_RESPONSE_BYTES:
            raise AIError("RESPONSE_TOO_LARGE")

    def event(self, value):
        if value == "[DONE]":
            return
        event = json.loads(value)
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise AIError("INVALID_RESPONSE")
        kind = event["type"]
        if kind in ("error", "response.failed", "response.incomplete"):
            raise AIError("INCOMPLETE_RESPONSE")
        item = event.get("item")
        if self.config.reasoning_effort == "off" and (
            kind.startswith("response.reasoning")
            or isinstance(item, dict)
            and item.get("type") == "reasoning"
        ):
            raise AIError("THINKING_NOT_DISABLED")
        if kind == "response.completed":
            if self.completed is not None or not isinstance(event.get("response"), dict):
                raise AIError("INVALID_RESPONSE")
            self.completed = event["response"]

    def finish(self):
        self.feed(b"", final=True)
        if self.completed is None or self.pending or self.fields:
            raise AIError("INCOMPLETE_RESPONSE")
        return self.completed


def parse_response_stream(config: AIConfig, raw: bytes) -> dict:
    stream = ResponseStream(config)
    stream.feed(raw)
    return stream.finish()


class AIClient:
    def __init__(self, config: AIConfig, key: str):
        self.config = config
        self.key = key

    def headers(self):
        if self.config.protocol == "anthropic_messages":
            return {"x-api-key": self.key, "anthropic-version": "2023-06-01"}
        return {"Authorization": "Bearer " + self.key}

    async def request(
        self, method: str, path: str, *, body=None, params=None, budget: RequestBudget = PROBE
    ):
        try:
            # 请求层只发送一次，AI 任务网络异常由队列退避。拒绝重定向，认证头不跨站。
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=budget.seconds, connect=10), trust_env=False
            ) as session:
                async with session.request(
                    method,
                    self.config.base_url + path,
                    json=body,
                    params=params,
                    headers=self.headers(),
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        code = {
                            401: "UPSTREAM_AUTH_FAILED",
                            403: "UPSTREAM_FORBIDDEN",
                            429: "UPSTREAM_RATE_LIMITED",
                        }.get(response.status, "UPSTREAM_REJECTED_REQUEST")
                        raise AIError(code)
                    stream = None
                    if (
                        self.config.protocol == "openai_responses"
                        and body
                        and body.get("stream") is True
                        and response.content_type == "text/event-stream"
                    ):
                        stream = ResponseStream(self.config)
                    chunks = []
                    size = 0
                    async for chunk in response.content.iter_chunked(65536):
                        if stream is not None:
                            stream.feed(chunk)
                        else:
                            size += len(chunk)
                            if size > MAX_RESPONSE_BYTES:
                                raise AIError("RESPONSE_TOO_LARGE")
                            chunks.append(chunk)
                    if stream is not None:
                        return stream.finish()
                    data = json.loads(b"".join(chunks))
                    if not isinstance(data, dict):
                        raise AIError("INVALID_RESPONSE")
                    return data
        except (aiohttp.ClientError, TimeoutError) as error:
            raise AIError("UPSTREAM_NETWORK_ERROR") from error
        except (ValueError, KeyError, TypeError) as error:
            raise AIError("INVALID_RESPONSE") from error

    def api_path(self, path: str) -> str:
        if self.config.protocol == "anthropic_messages" and not self.config.base_url.endswith(
            "/v1"
        ):
            return "/v1" + path
        return path

    async def models(self):
        result = []
        cursor = None
        seen = set()
        model_path = self.api_path("/models")
        cursor_name = "after_id" if self.config.protocol == "anthropic_messages" else "after"
        for _ in range(100):
            params = {cursor_name: cursor} if cursor else None
            data = await self.request("GET", model_path, params=params)
            rows = data.get("data")
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows
            ):
                raise AIError("INVALID_MODEL_LIST")
            result.extend({"id": row["id"]} for row in rows)
            if not data.get("has_more", False):
                return list({row["id"]: row for row in result}.values())
            cursor = data.get("last_id") or (result[-1]["id"] if result else None)
            if not cursor or cursor in seen:
                raise AIError("MODEL_PAGINATION_NOT_ADVANCING")
            seen.add(cursor)
        raise AIError("MODEL_LIST_TOO_LARGE")

    async def complete(
        self, system: str, user: str, *, budget: RequestBudget = PROBE
    ) -> Completion:
        path, body = payload(self.config, system, user, budget=budget)
        path = self.api_path(path)
        data = await self.request("POST", path, body=body, budget=budget)
        try:
            return parse(self.config, data)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise AIError("INVALID_RESPONSE") from error

    async def probe(self):
        models = await self.models()
        if self.config.model_id not in {model["id"] for model in models}:
            raise AIError("MODEL_NOT_IN_LIST")
        result = await self.complete(
            '仅输出 JSON 对象 {"ok":true}，不调用任何工具。', "请返回指定对象。"
        )
        try:
            valid = json.loads(result.text) == {"ok": True}
        except ValueError:
            valid = False
        if not valid:
            raise AIError("PROBE_OUTPUT_INVALID")
        if "qwen3.5:2b-q4_k_m" in self.config.model_id.lower():
            # Ollama 的 OpenAI 兼容层以 none 映射 false；只有明确零用量证据才允许启用。
            # 单靠参数被接受、没有可见思考文本，并不能证明 SUB2API 真正关闭思考。
            if result.usage.get("reasoning_tokens") != 0:
                raise AIError("QWEN_OFF_UNVERIFIED")
        return result.usage
