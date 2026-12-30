"""Does the caller's sentence need a look at the screen they are sharing?

Left to decide for itself, Qwen3.6 usually called view_shared_screen, but for follow-ups ("那华东呢？", "那这一页呢？")
it answered without looking and made up the numbers in 5 of 8 replays (2026-12-30). So while a caller shares, this is
decided first and the look happens before the model answers; 36 of 36 replays then looked and quoted the right numbers.

Measured with Qwen3.6-35B-A3B on vLLM: 29 sentences about the picture scored at least 0.73, 25 others at most 0.38
(55 ms per call).
"""

from __future__ import annotations

import logging
import re

from da_orchestrator.providers import ProviderError
from da_orchestrator.turn_judge import BinaryJudgeLLM

log = logging.getLogger(__name__)

THRESHOLD = 0.5
TIMEOUT_S = 1.0
SYSTEM = ("来电方正在 Webex 通话里把自己的屏幕（PPT、文档、网页等）共享给一个接电话的数字人助手，"
          "助手要先看一眼画面才能知道上面有什么。"
          "判断来电方的最后一句话，是否需要看当前画面才能正确回答。问画面里的内容、数字、图表、文字、原因、总结，"
          "问助手能不能看到或识别，或接着上一个关于画面的问题继续追问（例如“那这一页呢”“华东呢”），输出 1；"
          "画面里可能有答案的业务问题也输出 1。"
          "寒暄、道别、问助手自己、问时间日期、问机主的日程或联系方式、约会议、发消息、挂断、"
          "请助手共享它自己的窗口，输出 0。只输出一个数字。")
_ABOUT_SCREEN_RE = re.compile(
    r"这(?:一)?(?:页|张|个图|个表|里)|屏幕|画面|幻灯片|PPT|图表|看(?:得)?(?:到|见)|看一下|识别|总结|\b(?:screen|slide|page|chart|see)\b",
    re.IGNORECASE)


def may_be_about_screen(user_text: str) -> bool:
    return bool(_ABOUT_SCREEN_RE.search(user_text))


async def needs_look(llm: object, user_text: str, last_reply: str = "") -> bool:
    if isinstance(llm, BinaryJudgeLLM):
        try:
            probability = await llm.binary_probability(
                SYSTEM, f"助手刚才说：{last_reply[-200:] or '（无）'}\n来电方：{user_text[:300]}", timeout_s=TIMEOUT_S)
            log.info("screen question judged", extra={"probability": round(probability, 3)})
            return probability >= THRESHOLD
        except ProviderError as exc:
            log.warning("screen judge failed: %s", exc)
    return may_be_about_screen(user_text)
