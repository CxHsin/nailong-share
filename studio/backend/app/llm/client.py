from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings

# Approximate RMB pricing per 1M tokens (input_cny, output_cny) for transparent cost telemetry
MODEL_PRICING_CNY_PER_M: dict[str, tuple[float, float]] = {
    "qwen-plus": (0.8, 2.0),
    "qwen-turbo": (0.3, 0.6),
    "qwen-max": (2.4, 9.6),
    "qwen-vl-plus": (1.5, 4.5),
    "qwen3-vl-plus": (1.5, 4.5),
    "qwen-vl-max": (3.0, 9.0),
    "qwen2.5-vl-72b-instruct": (3.0, 9.0),
    "qwen3-asr-flash": (0.8, 2.0),
    "deepseek-chat": (2.0, 8.0),
    "gpt-4o-mini": (1.1, 4.4),
    "gpt-4o": (18.0, 72.0),
}


def estimate_cost_cny(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    low = model.lower()
    in_rate, out_rate = (1.5, 4.5)
    for prefix, rates in MODEL_PRICING_CNY_PER_M.items():
        if low.startswith(prefix):
            in_rate, out_rate = rates
            break
    return (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0


@dataclass
class LLMCallUsage:
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_cny: float = 0.0
    duration_ms: int = 0


class UsageAccumulator:
    def __init__(self) -> None:
        self.prompt_tokens: int = 0
        self.completion_tokens: int = 0
        self.cost_cny: float = 0.0

    def add(self, usage: LLMCallUsage) -> None:
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.cost_cny += usage.cost_cny


def extract_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


class OpenAICompatClient:
    """Unified OpenAI-compatible Text + Vision client with retry and token/cost telemetry."""

    def __init__(self, settings: Settings, timeout_sec: float = 90.0) -> None:
        self.settings = settings
        self.timeout_sec = timeout_sec

    async def chat_json(
        self,
        *,
        system_prompt: str,
        user_content: str | list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        max_retries: int = 3,
    ) -> tuple[dict[str, Any], LLMCallUsage]:
        if not self.settings.api_key:
            raise RuntimeError("未配置 LLM_API_KEY / DASHSCOPE_API_KEY，无法调用大模型。")

        target_model = model or self.settings.text_model
        url = f"{self.settings.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": target_model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if max_tokens is not None and max_tokens > 0:
            payload["max_tokens"] = max_tokens
        # Only request strict json_object on text-only calls (some VLM backends reject response_format)
        if isinstance(user_content, str):
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
        }

        last_err: Exception | None = None
        for attempt in range(max_retries):
            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:240]}")
                if resp.status_code >= 400:
                    raise ValueError(f"LLM API HTTP {resp.status_code}: {resp.text[:320]}")
                data = resp.json()
                raw_text = data["choices"][0]["message"]["content"]
                if isinstance(raw_text, list):
                    raw_text = "".join(
                        part.get("text", "") for part in raw_text if isinstance(part, dict)
                    )
                usage_obj = data.get("usage") or {}
                pt = int(usage_obj.get("prompt_tokens") or 0)
                ct = int(usage_obj.get("completion_tokens") or 0)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                usage = LLMCallUsage(
                    model=target_model,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cost_cny=estimate_cost_cny(target_model, pt, ct),
                    duration_ms=elapsed_ms,
                )
                parsed = extract_json_object(str(raw_text))
                return parsed, usage
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt + 1 < max_retries:
                    await asyncio.sleep(1.5 * (2**attempt))

        raise RuntimeError(f"LLM 调用重试 {max_retries} 次后失败: {last_err}")

    @staticmethod
    def encode_image_data_url(image_path: Path) -> str:
        raw = image_path.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        ext = image_path.suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext or 'png'}"
        return f"data:{mime};base64,{b64}"

    async def transcribe_audio_mp3(
        self,
        audio_path: Path,
        *,
        model: str | None = None,
        language: str = "zh",
        max_retries: int = 3,
    ) -> tuple[str, LLMCallUsage]:
        """Transcribe a short MP3 audio chunk using DashScope OpenAI-compatible qwen3-asr-flash."""
        if not self.settings.api_key:
            raise RuntimeError("未配置 API Key，无法调用云端语音识别。")

        target_model = model or self.settings.asr_model
        url = f"{self.settings.base_url}/chat/completions"
        b64 = base64.b64encode(audio_path.read_bytes()).decode("ascii")
        audio_data_uri = f"data:audio/mp3;base64,{b64}"

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": audio_data_uri},
                        }
                    ],
                }
            ],
            "asr_options": {
                "language": language,
                "enable_itn": True,
            },
        }
        headers = {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
        }

        last_err: Exception | None = None
        for attempt in range(max_retries):
            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:240]}")
                if resp.status_code >= 400:
                    raise ValueError(f"ASR API HTTP {resp.status_code}: {resp.text[:320]}")
                data = resp.json()
                raw_text = data["choices"][0]["message"]["content"]
                if isinstance(raw_text, list):
                    raw_text = "".join(
                        part.get("text", "") for part in raw_text if isinstance(part, dict)
                    )
                usage_obj = data.get("usage") or {}
                pt = int(usage_obj.get("prompt_tokens") or 0)
                ct = int(usage_obj.get("completion_tokens") or 0)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                usage = LLMCallUsage(
                    model=target_model,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cost_cny=estimate_cost_cny(target_model, pt, ct),
                    duration_ms=elapsed_ms,
                )
                return str(raw_text).strip(), usage
            except ValueError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt + 1 < max_retries:
                    await asyncio.sleep(1.5 * (2**attempt))

        raise RuntimeError(f"云端 ASR 调用重试 {max_retries} 次后失败: {last_err}")
