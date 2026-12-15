"""
Provider-agnostic, pluggable Local LLM Client for PBAS.

Supports connecting to an internal college LLM VM with zero code changes via `.env`:
  - LLM_ENABLED=true|false             (default: false)
  - LLM_PROVIDER=openai_compatible | ollama | custom_http | mock
  - LLM_BASE_URL=http://<llm-vm>:<port>/v1
  - LLM_API_KEY=<optional-secret>
  - LLM_AUTH_HEADER=Authorization      (or X-API-Key, etc.)
  - LLM_AUTH_PREFIX=Bearer             (or empty string for raw header value)
  - LLM_MODEL=qwen2.5:14b
  - LLM_TIMEOUT_SECONDS=60
  - LLM_TEMPERATURE=0.2
  - LLM_MAX_TOKENS=2500
  - LLM_CUSTOM_RESPONSE_PATH=response  (dotted path for custom_http responses)
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional, Type, TypeVar
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


@dataclass
class LlmConfig:
    enabled: bool
    provider: str
    base_url: str
    api_key: str
    auth_header: str
    auth_prefix: str
    model: str
    timeout_seconds: float
    temperature: float
    max_tokens: int
    custom_response_path: str

    @property
    def is_live_configured(self) -> bool:
        return bool(
            self.enabled
            and self.provider in ("openai_compatible", "ollama", "custom_http")
            and self.base_url
            and self.model
        )

    @property
    def safe_host(self) -> Optional[str]:
        if not self.base_url:
            return None
        try:
            parsed = urlparse(self.base_url)
            return parsed.netloc or parsed.path[:60]
        except Exception:
            return None


def load_llm_config() -> LlmConfig:
    enabled = os.getenv("LLM_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
    base_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    default_provider = "openai_compatible" if (enabled and base_url) else "mock"
    provider = os.getenv("LLM_PROVIDER", default_provider).strip().lower()
    if provider not in ("openai_compatible", "ollama", "custom_http", "mock"):
        provider = "mock"
    return LlmConfig(
        enabled=enabled,
        provider=provider,
        base_url=base_url,
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        auth_header=os.getenv("LLM_AUTH_HEADER", "Authorization").strip() or "Authorization",
        auth_prefix=os.getenv("LLM_AUTH_PREFIX", "Bearer").strip(),
        model=os.getenv("LLM_MODEL", "").strip(),
        timeout_seconds=max(5.0, min(300.0, float(os.getenv("LLM_TIMEOUT_SECONDS", "60")))),
        temperature=max(0.0, min(1.0, float(os.getenv("LLM_TEMPERATURE", "0.2")))),
        max_tokens=max(256, min(8192, int(os.getenv("LLM_MAX_TOKENS", "2500")))),
        custom_response_path=os.getenv("LLM_CUSTOM_RESPONSE_PATH", "response").strip() or "response",
    )


def _build_headers(cfg: LlmConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cfg.api_key:
        val = f"{cfg.auth_prefix} {cfg.api_key}".strip() if cfg.auth_prefix else cfg.api_key
        headers[cfg.auth_header] = val
    return headers


def _extract_dotted(data: Any, path: str) -> Any:
    cur = data
    for key in path.split("."):
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw LLM output (handles ```json code fences & prose)."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("LLM returned an empty response.")

    # Strip markdown fences if present
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: locate outermost {...}
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("LLM output did not contain a valid JSON object.")


async def call_llm_raw(cfg: LlmConfig, system_prompt: str, user_prompt: str) -> str:
    """Send a chat/completion request to the configured local LLM VM."""
    headers = _build_headers(cfg)
    async with httpx.AsyncClient(timeout=cfg.timeout_seconds) as client:
        if cfg.provider == "openai_compatible":
            url = cfg.base_url if cfg.base_url.endswith("/chat/completions") else f"{cfg.base_url}/chat/completions"
            payload = {
                "model": cfg.model,
                "temperature": cfg.temperature,
                "max_tokens": cfg.max_tokens,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            res = await client.post(url, headers=headers, json=payload)
            res.raise_for_status()
            data = res.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError("OpenAI-compatible LLM returned no choices.")
            return str((choices[0].get("message") or {}).get("content") or "")

        if cfg.provider == "ollama":
            url = cfg.base_url if cfg.base_url.endswith("/api/chat") else f"{cfg.base_url}/api/chat"
            payload = {
                "model": cfg.model,
                "stream": False,
                "format": "json",
                "options": {"temperature": cfg.temperature},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            res = await client.post(url, headers=headers, json=payload)
            res.raise_for_status()
            data = res.json()
            return str((data.get("message") or {}).get("content") or data.get("response") or "")

        if cfg.provider == "custom_http":
            payload = {
                "model": cfg.model,
                "system_prompt": system_prompt,
                "prompt": user_prompt,
                "temperature": cfg.temperature,
                "max_tokens": cfg.max_tokens,
            }
            res = await client.post(cfg.base_url, headers=headers, json=payload)
            res.raise_for_status()
            data = res.json()
            extracted = _extract_dotted(data, cfg.custom_response_path)
            if extracted is None:
                extracted = data.get("content") or data.get("text") or data.get("output") or json.dumps(data)
            return extracted if isinstance(extracted, str) else json.dumps(extracted)

    raise ValueError(f"Unsupported live LLM provider: {cfg.provider}")


async def generate_structured_json(
    system_prompt: str,
    user_prompt: str,
    schema_cls: Type[T],
    fallback_builder: Callable[[], dict[str, Any]],
) -> tuple[T, str, list[str]]:
    """
    Generate & strictly Pydantic-validate structured JSON via the configured local LLM VM.
    - Performs 1 automatic repair retry if the live LLM returns malformed JSON.
    - When LLM_ENABLED=false or LLM_PROVIDER=mock, uses the deterministic local parser
      (`fallback_builder`) so admins can test/demo end-to-end before the VM is online.
    Returns: (validated_model, source_mode, warnings)
    """
    cfg = load_llm_config()
    warnings: list[str] = []

    if not cfg.is_live_configured:
        raw_obj = fallback_builder()
        validated = schema_cls.model_validate(raw_obj)
        warnings.append(
            "Local LLM VM is not yet connected (running in Smart Local Draft mode). "
            "Set LLM_ENABLED=true, LLM_BASE_URL, and LLM_MODEL in .env to switch to your server LLM."
        )
        return validated, "local_heuristic", warnings

    last_err = ""
    current_prompt = user_prompt
    for attempt in range(2):
        try:
            raw_text = await call_llm_raw(cfg, system_prompt, current_prompt)
            obj = extract_json_object(raw_text)
            validated = schema_cls.model_validate(obj)
            return validated, f"llm:{cfg.provider}:{cfg.model}", warnings
        except (ValueError, ValidationError) as exc:
            last_err = str(exc)
            logger.warning("LLM structured JSON validation failed (attempt %d): %s", attempt + 1, last_err)
            current_prompt = (
                f"{user_prompt}\n\n"
                f"IMPORTANT: Your previous JSON response failed schema validation with:\n{last_err}\n"
                "Return ONLY a single valid JSON object matching the exact schema."
            )
        except httpx.HTTPError as exc:
            logger.error("Local LLM VM HTTP error: %s", exc)
            raise RuntimeError(f"Could not reach Local LLM VM ({cfg.safe_host}): {exc}") from exc

    raise RuntimeError(f"Local LLM output failed schema validation after retry: {last_err}")


async def get_llm_status(probe: bool = False) -> dict[str, Any]:
    """Return safe, secret-free LLM configuration & optional reachability status."""
    cfg = load_llm_config()
    status_obj: dict[str, Any] = {
        "enabled": cfg.enabled,
        "provider": cfg.provider,
        "configured": cfg.is_live_configured,
        "model": cfg.model or None,
        "host": cfg.safe_host,
        "mode_label": (
            f"Connected ({cfg.provider}: {cfg.model})"
            if cfg.is_live_configured
            else "Smart Local Draft Mode (LLM VM Standby)"
        ),
        "reachable": None,
        "probe_error": None,
    }

    if probe and cfg.is_live_configured:
        try:
            headers = _build_headers(cfg)
            probe_url = (
                f"{cfg.base_url}/models"
                if cfg.provider == "openai_compatible"
                else (f"{cfg.base_url}/api/tags" if cfg.provider == "ollama" else cfg.base_url)
            )
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(probe_url, headers=headers)
                status_obj["reachable"] = r.status_code < 500
                if not status_obj["reachable"]:
                    status_obj["probe_error"] = f"HTTP {r.status_code}"
        except Exception as exc:
            status_obj["reachable"] = False
            status_obj["probe_error"] = str(exc)

    return status_obj
