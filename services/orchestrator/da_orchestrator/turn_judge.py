"""Is the caller done talking? Lets the avatar adapter answer a complete utterance without waiting out the pause.

The avatar adapter's VAD treats 0.6 s of silence as a possible end of turn, transcribes it, and then keeps listening
for another 0.8 s in case the caller resumes the same sentence (people pause up to ~1 s mid-sentence). For an
utterance that is clearly complete ("他明天上午有空吗？") that wait is wasted; the adapter asks here and stops waiting
when the answer is a confident yes. The transcript's final full stop says nothing: ASR adds one to half sentences too.

Measured 2026-12-25 with Qwen3.6-35B-A3B on vLLM (54 ms per call): 30 typical half sentences scored at most 0.75;
clean complete questions and requests 0.82-1.0, and real turns that scored low were themselves cut off or garbled.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Protocol, runtime_checkable

from fastapi import APIRouter, Header, HTTPException, Request

from da_orchestrator.auth import Authenticator, AuthError
from da_orchestrator.metrics import Metrics
from da_orchestrator.providers import ProviderError

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 500
TIMEOUT_S = 1.0
SYSTEM = ("你在判断电话里对方这句话是否已经说完。输入是语音识别结果，句末的句号不可靠（说了一半停顿时也会被加上句号）。"
          "如果这句话本身已经是完整的问题、请求、回答、招呼或陈述（哪怕很短，例如“好的”“可以”“三点吧”“谢谢”），输出 1；"
          "如果明显只说了一半，后面还要接着说（例如停在“的”“如果”“因为”“然后”“那个”“我想”“能不能”“the”“if”“to”这类词上，"
          "或者只有主语、缺少要问或要做的事），输出 0。只输出一个数字。")


@runtime_checkable
class BinaryJudgeLLM(Protocol):
    async def binary_probability(self, system: str, user: str, *, timeout_s: float) -> float: ...


class TurnJudge:
    def __init__(self, llm: Any, auth: Authenticator, metrics: Metrics) -> None:
        self.llm = llm if isinstance(llm, BinaryJudgeLLM) else None
        self.auth = auth
        self.metrics = metrics

    async def complete_probability(self, text: str) -> float | None:
        """None when the LLM cannot judge (another provider, an error): the adapter then waits as before."""
        text = text.strip()[:MAX_TEXT_CHARS]
        if self.llm is None or not text:
            return None
        started = time.monotonic()
        try:
            probability = await self.llm.binary_probability(SYSTEM, f"对方：{text}", timeout_s=TIMEOUT_S)
        except ProviderError as exc:
            self.metrics.inc("turn_judge_total", outcome="error")
            log.warning("turn judge failed: %s", exc)
            return None
        self.metrics.inc("turn_judge_total", outcome="ok")
        log.info("turn judged", extra={"probability": round(probability, 3),
                                       "elapsed_ms": round((time.monotonic() - started) * 1000)})
        return probability

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/llm/v1/turn-complete")
        async def turn_complete(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
            try:
                self.auth.verify_internal_key(authorization)
            except AuthError as exc:
                raise HTTPException(status_code=401, detail=exc.code) from exc
            body = await request.json()
            text = body.get("text") if isinstance(body, dict) else None
            if not isinstance(text, str):
                raise HTTPException(status_code=400, detail="text must be a string")
            return {"complete_probability": await self.complete_probability(text)}

        return router
