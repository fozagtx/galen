"""Savant clients. Two REAL backends, no mock/fixture/scripted implementation anywhere:

  api       OpenAI SDK -> https://api.subq.ai/v1, model subq-savant-1.4 (needs SUBQ_API_KEY from the environment; never printed/logged/stored)
  opencode  keyless: `opencode run -m opencode/subq-savant-1.4-free --format json` with the packed context attached via -f

SAVANT_BACKEND selects; default is `api` when SUBQ_API_KEY is set, otherwise `opencode`. If neither works the phases halt as BLOCKED.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

from .schemas import validate

BASE_URL = "https://api.subq.ai/v1"
MODEL = "subq-savant-1.4"


class SavantError(Exception):
    pass


class MissingApiKey(SavantError):
    pass


class FatalSavantError(SavantError):
    """Auth failure, exhausted credit, context overflow: halt the run (no retry)."""


class SchemaViolation(SavantError):
    def __init__(self, errors, raw):
        super().__init__("; ".join(errors[:5]))
        self.errors, self.raw = errors, raw


@dataclass
class Usage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    token_count_basis: str = "measured (API usage)"


@dataclass
class SavantResponse:
    content: dict
    raw: str
    usage: Usage
    model: str = MODEL
    meta: dict = field(default_factory=dict)


def _scrub(msg: str) -> str:
    key = os.environ.get("SUBQ_API_KEY", "")
    if key:
        msg = msg.replace(key, "[redacted]")
    return re.sub(r"(sk|subq)[-_][A-Za-z0-9_\-]{8,}", "[redacted]", msg)


def require_key() -> str:
    key = os.environ.get("SUBQ_API_KEY")
    if not key:
        raise MissingApiKey("SUBQ_API_KEY not set. Live Savant calls are required for DIAGNOSE, ALTERNATIVE_NARRATIVE and "
                            "PLAN_PATCH; export SUBQ_API_KEY and rerun. There is no mock fallback by design.")
    return key


class LiveSavantClient:
    def __init__(self, base_url: str = BASE_URL, model: str = MODEL, timeout: float = 3600.0, max_retries: int = 3):
        self.base_url, self.model, self.timeout, self.max_retries = base_url, model, timeout, max_retries
        self._client = None

    def _sdk(self):
        if self._client is None:
            from openai import OpenAI
            self._client = OpenAI(api_key=require_key(), base_url=self.base_url, timeout=self.timeout, max_retries=0)
        return self._client

    def complete(self, messages: list[dict], schema: dict) -> SavantResponse:
        client = self._sdk()
        import openai
        last = None
        for attempt in range(self.max_retries + 1):
            try:
                r = client.chat.completions.create(model=self.model, messages=messages, response_format={"type": "json_object"})  # api.subq.ai rejects temperature != 1, so it is omitted
                break
            except (openai.AuthenticationError, openai.PermissionDeniedError) as e:
                raise FatalSavantError(f"authentication failed: {_scrub(str(e))}") from None
            except openai.BadRequestError as e:
                raise FatalSavantError(f"bad request (possibly context overflow): {_scrub(str(e))}") from None
            except openai.APIStatusError as e:
                if e.status_code == 402 or "credit" in str(e).lower() or "quota" in str(e).lower():
                    raise FatalSavantError(f"out of credit/quota: {_scrub(str(e))}") from None
                last = e
            except (openai.APIConnectionError, openai.APITimeoutError) as e:
                last = e
            time.sleep(2 ** attempt)
        else:
            raise SavantError(f"Savant unavailable after retries: {_scrub(str(last))}")
        raw = r.choices[0].message.content or ""
        u = r.usage
        cached = 0
        d = getattr(u, "prompt_tokens_details", None)
        if d is not None:
            cached = getattr(d, "cached_tokens", 0) or 0
        from ..context.budget import cost
        usage = Usage(u.prompt_tokens, cached, u.completion_tokens, cost(u.prompt_tokens, cached, u.completion_tokens))
        try:
            content = json.loads(raw)
        except json.JSONDecodeError as e:
            raise SchemaViolation([f"not valid JSON: {e}"], raw)
        errs = validate(content, schema)
        if errs:
            raise SchemaViolation(errs, raw)
        return SavantResponse(content, raw, usage, getattr(r, "model", self.model))


class OpenCodeSavantClient:
    """Keyless backend through the OpenCode CLI (free Savant model). Same schema validation as the API backend."""

    def __init__(self, model: str | None = None, timeout: int = 3600):
        from .opencode_backend import MODEL as M
        self.model, self.timeout = model or M, timeout

    def complete(self, messages: list[dict], schema: dict) -> SavantResponse:
        import shutil
        from .opencode_backend import call_opencode, extract_json
        if not shutil.which("opencode"):
            raise FatalSavantError("opencode CLI not found on PATH (SAVANT_BACKEND=opencode needs it)")
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        user = "\n\n".join(m["content"] for m in messages if m["role"] != "system")
        ev = call_opencode(system, user, self.model, self.timeout)
        if ev["rc"] != 0 or (ev["errors"] and not ev["text"].strip()):
            msg = _scrub("; ".join(ev["errors"]) or ev["stderr"] or f"opencode exited {ev['rc']}")
            raise FatalSavantError(f"opencode call failed: {msg}") if any(k in msg.lower() for k in ("larger than", "context", "limit", "auth", "quota")) else SavantError(msg)
        u = ev["usage"]
        usage = Usage(u["input"], u["cache_read"], u["output"], u["cost"], "measured (opencode step_finish tokens; free model, cost 0)")
        try:
            content = extract_json(ev["text"])
        except (ValueError, json.JSONDecodeError) as e:
            raise SchemaViolation([f"not valid JSON: {e}"], ev["text"])
        errs = validate(content, schema)
        if errs:
            raise SchemaViolation(errs, ev["text"])
        return SavantResponse(content, ev["text"], usage, self.model, {"backend": "opencode", "reasoning_tokens": u["reasoning"]})


def make_client():
    backend = os.environ.get("SAVANT_BACKEND") or ("api" if os.environ.get("SUBQ_API_KEY") else "opencode")
    if backend == "api":
        return LiveSavantClient()
    if backend == "opencode":
        return OpenCodeSavantClient()
    if backend == "none":
        return NoBackend()
    raise SavantError(f"unknown SAVANT_BACKEND {backend!r} (use api or opencode)")


class NoBackend:
    """Explicitly disabled model access (SAVANT_BACKEND=none): every model-facing phase halts as BLOCKED. Used by the deterministic tests."""

    def complete(self, messages, schema):
        raise MissingApiKey("SAVANT_BACKEND=none: model access disabled; model-facing phases are BLOCKED")
