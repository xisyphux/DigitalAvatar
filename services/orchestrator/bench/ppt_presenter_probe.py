"""PPT presenter probe: plays both the desktop client and OAC against a running orchestrator.

Syncs a skill that only names the deck, asks for a presentation, uploads the deck when the LLM opens
it, then narrates N slides (reporting each slide's playback as finished), asks a question mid-talk and
says "continue". Prints the replies, first-token times and triggers, so tool use and narration quality
of the configured LLM can be checked without WebRTC, TTS or a GPU avatar.

    uv run python services/orchestrator/bench/ppt_presenter_probe.py --deck /path/to/deck.pptx --slides 4
    # time budget: the plan, budget and per-slide length targets for a timed request
    uv run python services/orchestrator/bench/ppt_presenter_probe.py --deck deck.pptx --request "请用5分钟介绍这个PPT"

Tokens come from ``--env-file`` (default deploy/.env: DA_CLIENT_ACCESS_TOKENS, DA_INTERNAL_LLM_KEY).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import websockets

PERSONA = "你是一个友好、简洁的实时数字人助手。用两三句口语化的中文回答，并使用正常的标点符号。"


def env_value(env_file: Path, key: str) -> str:
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(f"{key} missing in {env_file}")


class Probe:
    def __init__(self, args: argparse.Namespace) -> None:
        self.base = args.orchestrator.rstrip("/")
        self.deck = Path(args.deck)
        self.skill_path = args.skill_path or str(self.deck)
        self.request = args.request
        self.client_token = env_value(args.env_file, "DA_CLIENT_ACCESS_TOKENS").split(",")[0]
        self.internal_key = env_value(args.env_file, "DA_INTERNAL_LLM_KEY")
        self.http = httpx.AsyncClient(timeout=180)
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.history: list[dict[str, Any]] = [{"role": "system", "content": PERSONA}]
        self.seq = 0
        self.sid = self.token = ""
        self.ws: Any = None

    async def send(self, type_: str, payload: dict[str, Any]) -> None:
        self.seq += 1
        await self.ws.send(json.dumps({
            "schema_version": "1.2", "type": type_, "event_id": uuid.uuid4().hex, "session_id": self.sid,
            "seq": self.seq, "timestamp_ms": int(time.time() * 1000), "source": "desktop-client", "payload": payload,
        }))

    async def reader(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if msg["type"] == "presentation.file_request":
                started = time.perf_counter()
                resp = await self.http.put(msg["payload"]["upload_url"], content=self.deck.read_bytes(),
                                           headers={"Authorization": f"Bearer {self.token}"})
                print(f"  [client] upload {msg['payload']['path']!r} → {resp.status_code} "
                      f"({time.perf_counter() - started:.2f}s)")
            elif msg["type"] in ("presentation.state", "avatar.trigger"):
                await self.events.put(msg)

    async def wait_event(self, type_: str, status: str | None = None, wait_s: float = 30) -> dict[str, Any]:
        while True:
            msg = await asyncio.wait_for(self.events.get(), wait_s)
            if msg["type"] == type_ and (status is None or msg["payload"].get("status") == status):
                payload: dict[str, Any] = msg["payload"]
                return payload

    async def say(self, text: str) -> tuple[str, float | None]:
        """One OAC turn: the full history goes to /llm/v1, as OAC's LLM handler does."""
        self.history.append({"role": "user", "content": text})
        started, first, parts = time.perf_counter(), None, []
        async with self.http.stream(
            "POST", f"{self.base}/llm/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.internal_key}", "X-DA-Session-Id": self.sid},
            json={"model": "x", "messages": self.history, "stream": True},
        ) as resp:
            async for line in resp.aiter_lines():
                if line.startswith("data: ") and line != "data: [DONE]":
                    content = json.loads(line[6:])["choices"][0]["delta"].get("content")
                    if content:
                        first = first or time.perf_counter() - started
                        parts.append(content)
        reply = "".join(parts)
        self.history.append({"role": "assistant", "content": reply})
        return reply, first

    async def played(self, key: str) -> None:
        await self.send("avatar.playback", {"phase": "started", "stream_key": key})
        await self.send("avatar.playback", {"phase": "ended", "stream_key": key})

    async def run(self, slides: int) -> None:
        resp = await self.http.post(f"{self.base}/v1/sessions",
                                    headers={"Authorization": f"Bearer {self.client_token}"},
                                    json={"client": {"platform": "probe", "app_version": "0"}})
        resp.raise_for_status()
        session = resp.json()
        self.sid, self.token = session["session_id"], session["session_token"]
        self.ws = await websockets.connect(f"{session['ws_url']}?token={self.token}", max_size=2**22)
        try:
            await self.send("session.hello", {"client": {"platform": "probe", "app_version": "0"}})
            reader = asyncio.create_task(self.reader())
            await self.send("skill.sync", {"skills": [{
                "name": "present-ppt", "description": "当用户要求讲解、介绍或汇报 PPT 时使用",
                "body": f"# PPT 讲解\n\nPPT 文件位置：{self.skill_path}\n"}]})
            reply, first = await self.say(self.request)
            print(f"[open] first={first and round(first, 2)}s reply={reply!r}")
            state = await self.wait_event("presentation.state", "presenting", 10)
            print(f"[plan] {state['plan']} budget_ms={state.get('budget_ms')}")
            key = "lead-in"
            for index in range(slides):
                await self.played(key)
                trigger = await self.wait_event("avatar.trigger", wait_s=15)
                reply, first = await self.say(trigger["token"])
                print(f"[{trigger['reason']}] first={first and round(first, 2)}s chars={len(reply)}\n    {reply}")
                key = f"slide-{index}"
            reply, _ = await self.say("等一下，刚才这页的重点是什么？")
            print(f"[question] {reply!r}")
            reply, _ = await self.say("好的，请继续讲")
            print(f"[continue] {reply!r}")
            await self.played("continue")
            print(f"[after continue] {(await self.wait_event('avatar.trigger', wait_s=15))['reason']}")
            reader.cancel()
        finally:
            await self.ws.close()
            await self.http.delete(f"{self.base}/v1/sessions/{self.sid}",
                                   headers={"Authorization": f"Bearer {self.token}"})
            await self.http.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--orchestrator", default="http://127.0.0.1:8100")
    parser.add_argument("--deck", required=True, help=".pptx uploaded when the LLM opens the deck")
    parser.add_argument("--skill-path", default=None, help="path written in the skill (default: --deck)")
    parser.add_argument("--slides", type=int, default=3)
    parser.add_argument("--request", default="请帮我讲解一下这份PPT", help="what the user asks for")
    parser.add_argument("--env-file", type=Path, default=Path("deploy/.env"))
    args = parser.parse_args()
    asyncio.run(Probe(args).run(args.slides))


if __name__ == "__main__":
    main()
