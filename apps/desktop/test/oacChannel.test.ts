import { describe, expect, it } from "vitest";
import { buildInterrupt, buildSendHumanText, OAC_OPEN_MESSAGES, parseOacMessage } from "../src/lib/oacChannel.js";

describe("OAC data channel messages", () => {
  it("builds SendHumanText and Interrupt in OAC's format", () => {
    expect(JSON.parse(buildSendHumanText("你好", { requestId: "r1", streamKey: "s1" }))).toEqual({
      header: { name: "SendHumanText", request_id: "r1" },
      payload: { request_id: "r1", stream_key: "s1", mode: "full_text", text: "你好", end_of_speech: true },
    });
    expect(JSON.parse(buildInterrupt("r2"))).toEqual({ header: { name: "Interrupt", request_id: "r2" }, payload: {} });
    expect(OAC_OPEN_MESSAGES).toEqual(["handshake", '{"type":"init"}']);
  });

  it("parses echoes, signals, fastrtc logs and garbage", () => {
    const echo = (name: string, payload: object) => JSON.stringify({ header: { name, request_id: "x" }, payload });
    expect(parseOacMessage(echo("EchoHumanText", { stream_key: "k", mode: "full_text", text: "hi", end_of_speech: false })))
      .toEqual({ kind: "human_text", streamKey: "k", text: "hi", mode: "full_text", endOfSpeech: false });
    expect(parseOacMessage(echo("EchoAvatarText", { stream_key: "k2", text: "yo", end_of_speech: true })))
      .toEqual({ kind: "avatar_text", streamKey: "k2", text: "yo", mode: "increment", endOfSpeech: true });
    expect(parseOacMessage(echo("ChatSignal", { type: "STREAM_BEGIN", source_type: "x", stream_key: "k3" })))
      .toMatchObject({ kind: "chat_signal", signalType: "STREAM_BEGIN", streamKey: "k3" });
    expect(parseOacMessage(echo("Error", { message: "boom" }))).toEqual({ kind: "error", message: "boom" });
    expect(parseOacMessage(JSON.stringify({ type: "log", data: "pause" }))).toEqual({ kind: "log" });
    expect(parseOacMessage(echo("AvatarHeartbeat", {}))).toEqual({ kind: "other", name: "AvatarHeartbeat" });
    expect(parseOacMessage("not json")).toEqual({ kind: "invalid", raw: "not json" });
  });
});
