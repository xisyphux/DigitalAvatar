"""Vision-language providers: describe a single consented frame for the current question."""

from __future__ import annotations

from typing import Protocol

import httpx

from da_orchestrator.providers.llm import ProviderError

VLM_SYSTEM_PROMPT = (
    "你是数字人助手的视觉模块。根据图片，用一到两句简洁中文客观描述与用户问题相关的内容，"
    "例如用户手中的物品、周围环境。不要推测身份、年龄、种族、健康等敏感属性。"
)


class VLMProvider(Protocol):
    name: str

    async def describe(self, *, image_b64: str, mime: str, question: str) -> str: ...

    async def aclose(self) -> None: ...


class OpenAICompatibleVLM:
    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, timeout_s: float,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._model = model
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            transport=transport,
        )

    async def describe(self, *, image_b64: str, mime: str, question: str) -> str:
        body = {
            "model": self._model,
            "max_tokens": 160,
            "messages": [
                {"role": "system", "content": VLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
                        {"type": "text", "text": f"用户的问题：{question}"},
                    ],
                },
            ],
        }
        try:
            resp = await self._client.post("chat/completions", json=body)
        except httpx.TimeoutException as exc:
            raise ProviderError("VLM upstream timeout", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"VLM upstream error: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise ProviderError(f"VLM upstream HTTP {resp.status_code}")
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, ValueError) as exc:
            raise ProviderError("VLM upstream returned malformed response") from exc
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        return str(content).strip()

    async def aclose(self) -> None:
        await self._client.aclose()


class MockVLM:
    name = "mock"

    async def describe(self, *, image_b64: str, mime: str, question: str) -> str:
        approx_kib = len(image_b64) * 3 // 4 // 1024
        return f"一张约 {approx_kib} KiB 的摄像头画面（模拟视觉模型，未做真实识别）"

    async def aclose(self) -> None:
        return None
