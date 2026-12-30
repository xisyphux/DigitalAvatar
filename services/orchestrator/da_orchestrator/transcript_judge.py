"""Which of two transcripts of the same utterance is what the caller said?

The avatar adapter transcribes every utterance twice (SenseVoice, then Qwen3-ASR). The second is better overall but
not always: on a Webex call of 2026-12-29 it turned "今天周几？" into "今天周记。" and "你能 share PPT吗？" into
"你能视一个PPT吗？", both of which the first pass had right. When the two differ, the adapter asks here.

Measured 2026-12-30 with Qwen3.6-35B-A3B on vLLM, Edge TTS speech in 4 Chinese and 3 English voices with band
limiting and noise (transcripts exactly right, second pass alone -> with this judge at 0.6): 594 -> 605 of 708 clips
on call phrases, 374 -> 381 of 432 on phrases never looked at while tuning; it replaced a better second transcript
twice and never. It also chose correctly for all 10 differing pairs in the logs of real calls.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request

from da_orchestrator.auth import Authenticator, AuthError
from da_orchestrator.metrics import Metrics
from da_orchestrator.providers import ProviderError
from da_orchestrator.turn_judge import MAX_TEXT_CHARS, TIMEOUT_S, BinaryJudgeLLM

log = logging.getLogger(__name__)

SYSTEM = ("电话里对方说的同一句话，被两个语音识别系统听成了不同的文字，至少一个有听错的字（常见的是同音字、近音字，"
          "或把夹在中文里的英文词如 share、meeting、review 听成了中文字）。对方在和一个接电话的数字人助手说话，"
          "常问日程、会议、共享屏幕、PPT、时间日期、公司和项目。判断哪一个更像对方真正说的话：意思通顺、符合日常说法。"
          "数字写成汉字还是阿拉伯数字、标点和大小写都不算差别。第一个更可能是原话输出 1，第二个更可能是原话输出 0。"
          "只输出一个数字。")


class TranscriptJudge:
    def __init__(self, llm: Any, auth: Authenticator, metrics: Metrics) -> None:
        self.llm = llm if isinstance(llm, BinaryJudgeLLM) else None
        self.auth = auth
        self.metrics = metrics

    async def first_probability(self, first: str, second: str) -> float | None:
        """Probability that ``first`` is what was said; None when the LLM cannot judge."""
        first, second = first.strip()[:MAX_TEXT_CHARS], second.strip()[:MAX_TEXT_CHARS]
        if self.llm is None or not first or not second:
            return None
        started = time.monotonic()
        try:
            # The model favours whichever comes first, so both orders are asked and averaged.
            forward, backward = await asyncio.gather(self._ask(first, second), self._ask(second, first))
        except ProviderError as exc:
            self.metrics.inc("transcript_judge_total", outcome="error")
            log.warning("transcript judge failed: %s", exc)
            return None
        probability = (forward + 1 - backward) / 2
        self.metrics.inc("transcript_judge_total", outcome="ok")
        log.info("transcripts judged", extra={"probability": round(probability, 3),
                                              "elapsed_ms": round((time.monotonic() - started) * 1000)})
        return probability

    async def _ask(self, first: str, second: str) -> float:
        assert self.llm is not None
        return await self.llm.binary_probability(SYSTEM, f"第一个：{first}\n第二个：{second}", timeout_s=TIMEOUT_S)

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.post("/llm/v1/pick-transcript")
        async def pick_transcript(request: Request, authorization: str | None = Header(default=None)) -> dict[str, Any]:
            try:
                self.auth.verify_internal_key(authorization)
            except AuthError as exc:
                raise HTTPException(status_code=401, detail=exc.code) from exc
            body = await request.json()
            first, second = (body.get("first"), body.get("second")) if isinstance(body, dict) else (None, None)
            if not isinstance(first, str) or not isinstance(second, str):
                raise HTTPException(status_code=400, detail="first and second must be strings")
            return {"first_probability": await self.first_probability(first, second)}

        return router
