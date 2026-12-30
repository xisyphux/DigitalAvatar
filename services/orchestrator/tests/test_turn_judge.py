"""The judges: is a caller's utterance complete, and which of two transcripts is right (one token's logprobs)."""

from __future__ import annotations

import json
import math
from collections.abc import Callable

import httpx
from da_orchestrator.providers.llm import MockLLM, OpenAICompatibleLLM
from fastapi.testclient import TestClient
from orch_helpers import INTERNAL_KEY

HEADERS = {"Authorization": f"Bearer {INTERNAL_KEY}"}


def test_the_probability_comes_from_the_one_and_zero_tokens(app_factory: Callable[..., TestClient]) -> None:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        top = [{"token": "1", "logprob": math.log(0.6)}, {"token": "0", "logprob": math.log(0.2)},
               {"token": "好", "logprob": math.log(0.1)}]
        return httpx.Response(200, json={"choices": [{"message": {"content": "1"},
                                                      "logprobs": {"content": [{"token": "1", "top_logprobs": top}]}}]})

    llm = OpenAICompatibleLLM("http://llm.test/v1", "k", "qwen", 5, transport=httpx.MockTransport(handler))
    client = app_factory(llm=llm)
    resp = client.post("/llm/v1/turn-complete", headers=HEADERS, json={"text": "他明天上午有空吗？"})
    assert resp.status_code == 200 and abs(resp.json()["complete_probability"] - 0.75) < 1e-6
    assert sent[0]["max_tokens"] == 1 and sent[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent[0]["messages"][-1]["content"].endswith("他明天上午有空吗？")
    assert client.post("/llm/v1/turn-complete", json={"text": "x"}).status_code == 401
    assert 'turn_judge_total{outcome="ok"} 1' in client.get("/metrics").text


def test_without_a_judging_llm_the_answer_is_unknown(app_factory: Callable[..., TestClient]) -> None:
    client = app_factory(llm=MockLLM(0))
    resp = client.post("/llm/v1/turn-complete", headers=HEADERS, json={"text": "好的"})
    assert resp.json() == {"complete_probability": None}


def test_the_transcript_judge_averages_both_orders(app_factory: Callable[..., TestClient]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        user = json.loads(request.content)["messages"][-1]["content"]
        yes = 0.9 if user.startswith("第一个：今天周几") else 0.3  # asked the other way round: "第一个：今天周记"
        top = [{"token": "1", "logprob": math.log(yes)}, {"token": "0", "logprob": math.log(1 - yes)}]
        return httpx.Response(200, json={"choices": [{"logprobs": {"content": [{"top_logprobs": top}]}}]})

    llm = OpenAICompatibleLLM("http://llm.test/v1", "k", "qwen", 5, transport=httpx.MockTransport(handler))
    client = app_factory(llm=llm)
    body = {"first": "今天周几？", "second": "今天周记。"}
    resp = client.post("/llm/v1/pick-transcript", headers=HEADERS, json=body)
    assert abs(resp.json()["first_probability"] - 0.8) < 1e-6
    assert client.post("/llm/v1/pick-transcript", json=body).status_code == 401
    assert client.post("/llm/v1/pick-transcript", headers=HEADERS, json={"first": "x"}).status_code == 400


def test_the_transcript_judge_is_undecided_when_the_llm_fails(app_factory: Callable[..., TestClient]) -> None:
    llm = OpenAICompatibleLLM("http://llm.test/v1", "k", "qwen", 5,
                              transport=httpx.MockTransport(lambda _request: httpx.Response(500)))
    resp = app_factory(llm=llm).post("/llm/v1/pick-transcript", headers=HEADERS, json={"first": "a", "second": "b"})
    assert resp.status_code == 200 and resp.json() == {"first_probability": None}
