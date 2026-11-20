#!/usr/bin/env python3
"""Fake `codex app-server` (stdio JSONL JSON-RPC) for provider tests.

Implements the subset of the protocol the orchestrator uses, as observed with codex-cli 0.171.0.
Behaviour is selected with FAKE_CODEX_MODE; every received message is appended to FAKE_CODEX_LOG.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any

MODE = os.environ.get("FAKE_CODEX_MODE", "ok")
LOG = os.environ.get("FAKE_CODEX_LOG")
THREAD_START_DELAY_S = float(os.environ.get("FAKE_CODEX_THREAD_START_DELAY_S", "0"))
_lock = threading.Lock()
_interrupted: dict[str, threading.Event] = {}
_approval_answered = threading.Event()


def log(entry: dict[str, Any]) -> None:
    if LOG:
        with _lock, open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def send(message: dict[str, Any]) -> None:
    with _lock:
        sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def note(method: str, **params: Any) -> None:
    send({"method": method, "params": params})


def completed(thread_id: str, turn_id: str, status: str, error: dict[str, Any] | None = None) -> None:
    note("turn/completed", threadId=thread_id,
         turn={"id": turn_id, "items": [], "status": status, "error": error})


def delta(thread_id: str, turn_id: str, item_id: str, text: str) -> None:
    note("item/agentMessage/delta", threadId=thread_id, turnId=turn_id, itemId=item_id, delta=text)


def agent_item(thread_id: str, turn_id: str, item_id: str, phase: str | None = None) -> None:
    note("item/started", threadId=thread_id, turnId=turn_id, startedAtMs=0,
         item={"type": "agentMessage", "id": item_id, "text": "", "phase": phase})


def run_turn(thread_id: str, turn_id: str, params: dict[str, Any]) -> None:
    note("turn/started", threadId=thread_id, turn={"id": turn_id, "items": [], "status": "inProgress"})
    if MODE == "crash":
        os._exit(3)
    if MODE == "hang":
        return  # turn stays in progress and never emits anything
    if MODE == "auth401":
        note("error", threadId=thread_id, turnId=turn_id, willRetry=True,
             error={"message": "Reconnecting... 1/5",
                    "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": 401}}})
        return  # a real server keeps retrying; the client must give up on its own
    if MODE == "fail":
        completed(thread_id, turn_id, "failed", {"message": "usage limit reached"})
        return
    if MODE == "approval":
        send({"id": 900, "method": "item/commandExecution/requestApproval",
              "params": {"threadId": thread_id, "turnId": turn_id, "itemId": "c1"}})
        _approval_answered.wait(2.0)  # like the real server, block the turn until the client answers
    if MODE == "commentary":
        agent_item(thread_id, turn_id, "pre", phase="commentary")
        delta(thread_id, turn_id, "pre", "我先查一下文件。")
    if MODE == "slow":
        stop = _interrupted.setdefault(turn_id, threading.Event())
        agent_item(thread_id, turn_id, "m1")
        for i in range(500):
            if stop.wait(0.02):
                completed(thread_id, turn_id, "interrupted")
                return
            delta(thread_id, turn_id, "m1", f"c{i}")
        completed(thread_id, turn_id, "completed")
        return
    if MODE == "vision":
        image = next((i for i in params["input"] if i.get("type") == "localImage"), {})
        path = image.get("path", "")
        exists = bool(path) and os.path.exists(path)
        log({"vision_path": path, "exists": exists, "size": os.path.getsize(path) if exists else -1})
        agent_item(thread_id, turn_id, "m1")
        delta(thread_id, turn_id, "m1", "用户手里拿着一个红色杯子。")
        completed(thread_id, turn_id, "completed")
        return
    agent_item(thread_id, turn_id, "m1")
    for text in ("你好", "，", "世界"):
        delta(thread_id, turn_id, "m1", text)
    # Notifications for other threads must be ignored by the client.
    delta("other-thread", "other-turn", "x", "LEAK")
    completed(thread_id, turn_id, "completed")


def main() -> None:
    log({"argv": sys.argv[1:], "pid": os.getpid(), "codex_home": os.environ.get("CODEX_HOME"),
         "leaked_da_env": sorted(k for k in os.environ if k.startswith("DA_"))})
    counter = 0
    for line in sys.stdin:
        message = json.loads(line)
        log(message)
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}
        if method is None:
            if msg_id == 900:
                _approval_answered.set()
            continue  # response to one of our server requests (logged above)
        if method == "initialize":
            send({"id": msg_id, "result": {"userAgent": "fake", "codexHome": "/tmp/fake",
                                           "platformFamily": "unix", "platformOs": "linux"}})
        elif method == "account/read":
            account = None if MODE == "auth" else {"type": "chatgpt", "email": "x@example.com", "planType": "plus"}
            send({"id": msg_id, "result": {"account": account, "requiresOpenaiAuth": True}})
        elif method == "thread/start":
            counter += 1
            log({"thread_started": f"thr-{counter}"})
            reply = {"id": msg_id, "result": {"thread": {"id": f"thr-{counter}"}, "model": "fake-model"}}
            threading.Timer(THREAD_START_DELAY_S, send, args=(reply,)).start()
        elif method == "turn/start":
            counter += 1
            thread_id, turn_id = params["threadId"], f"turn-{counter}"
            send({"id": msg_id, "result": {"turn": {"id": turn_id, "items": [], "status": "inProgress"}}})
            threading.Thread(target=run_turn, args=(thread_id, turn_id, params), daemon=True).start()
        elif method == "turn/interrupt":
            _interrupted.setdefault(params["turnId"], threading.Event()).set()
            send({"id": msg_id, "result": {}})
        elif method == "thread/unsubscribe":
            send({"id": msg_id, "result": {"status": "unsubscribed"}})
        elif msg_id is not None:
            send({"id": msg_id, "error": {"code": -32601, "message": f"unknown method {method}"}})


if __name__ == "__main__":
    main()
