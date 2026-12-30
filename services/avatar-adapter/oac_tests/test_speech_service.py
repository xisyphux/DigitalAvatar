"""Speech-service integration of the OAC handlers: ASR second pass, cloned voices, and the stdlib client."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import numpy as np
import pytest
from chat_engine.data_models.chat_data_type import ChatDataType
from chat_engine.data_models.chat_stream import ChatStreamIdentity
from da_bridge import asr_handler_sensevoice_empty_signal as adapted_asr
from da_bridge import tts_handler_edgetts_interruptible as adapted_tts
from da_bridge.session_voices import parse_voice
from da_bridge.speech_client import SpeechClient, SpeechServiceError, VoiceNotFound

CLONE = "clone:" + "0123456789abcdef" * 2


def test_cloned_voice_ids_are_accepted_as_session_voices() -> None:
    assert parse_voice(CLONE, None, None).voice == CLONE
    for bad in ("clone:xyz", "clone:" + "0" * 31, "clone:" + "G" * 32):
        with pytest.raises(ValueError):
            parse_voice(bad, None, None)


class FakeSpeech:
    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self.text, self.error, self.calls = text, error, 0

    def transcribe(self, audio: np.ndarray) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.text


def _transcribe(monkeypatch, raw: str, speech: FakeSpeech, judge=None) -> list:
    handler = adapted_asr.HandlerASREmptySignal()
    handler.model = SimpleNamespace(generate=lambda **_kwargs: [{"text": raw}])
    handler.da_speech = speech
    handler.da_transcript_judge = judge
    submitted, signals = [], []
    context = SimpleNamespace(
        audio_slice_context=SimpleNamespace(flush=lambda: None),
        output_audios=[np.zeros(16000, dtype=np.float32)],
        audio_dump_file=None,
        emit_signal=signals.append,
        submit_data=lambda bundle, **_kwargs: submitted.append(bundle.get_main_data()),
    )
    inputs = SimpleNamespace(type=ChatDataType.HUMAN_AUDIO, data=SimpleNamespace(get_main_data=lambda: None),
                             is_last_data=True,
                             stream_id=ChatStreamIdentity(data_type=ChatDataType.HUMAN_AUDIO, builder_id=1,
                                                          stream_id=2))
    monkeypatch.setattr(adapted_asr, "DataBundle", lambda _definition: SimpleNamespace(
        set_main_data=lambda text: setattr(context, "text", text), get_main_data=lambda: context.text))
    handler.handle(context, inputs, {ChatDataType.HUMAN_TEXT: SimpleNamespace(definition=object())})
    return submitted + [("empty-signal",) for _ in signals]


SPEECH = "<|en|><|NEUTRAL|><|Speech|><|withitn|>"


def test_second_pass_text_replaces_sensevoice(monkeypatch) -> None:
    speech = FakeSpeech("Hi, who am I talking to?")
    assert _transcribe(monkeypatch, SPEECH + "Hi, who am.", speech) == ["Hi, who am I talking to?"]


def test_sensevoice_text_is_used_when_the_service_fails(monkeypatch) -> None:
    speech = FakeSpeech(error=SpeechServiceError("down"))
    assert _transcribe(monkeypatch, SPEECH + "Hi, who am.", speech) == ["Hi, who am."]


@pytest.mark.parametrize(("first", "second", "probability", "asked", "submitted"), [
    ("今天周几？", "今天周记。", 0.9, 1, "今天周几？"),  # Webex call of 2026-12-29
    ("你天看到我的事。", "你能看到我的事儿吗？", 0.06, 1, "你能看到我的事儿吗？"),
    ("今天周几？", "今天周记。", None, 1, "今天周记。"),  # judge unreachable: the second pass wins as before
    ("你能 sharePPT吗？", "你能share PPT吗。", 0.9, 0, "你能share PPT吗。"),  # same words: not worth asking
])
def test_the_judge_picks_between_differing_transcripts(monkeypatch, first, second, probability, asked,
                                                       submitted) -> None:
    pairs = []
    judge = SimpleNamespace(first_probability=lambda a, b: pairs.append((a, b)) or probability)
    raw = "<|zh|><|NEUTRAL|><|Speech|><|withitn|>" + first
    assert _transcribe(monkeypatch, raw, FakeSpeech(second), judge) == [submitted]
    assert pairs == [(first, second)] * asked


@pytest.mark.parametrize("raw", ["<|nospeech|><|EMO_UNKNOWN|><|Event_UNK|>", "<|en|><|NEUTRAL|><|Cough|>Ah.",
                                 SPEECH + "The."])
def test_noise_is_dropped_before_the_second_pass(monkeypatch, raw: str) -> None:
    speech = FakeSpeech("Something hallucinated.")
    assert _transcribe(monkeypatch, raw, speech) == [("empty-signal",)]
    assert speech.calls == 0


def test_second_pass_filler_counts_as_noise(monkeypatch) -> None:
    assert _transcribe(monkeypatch, SPEECH + "Uh huh.", FakeSpeech("Um.")) == [("empty-signal",)]


class FakeCloneSpeech:
    def __init__(self, pieces: int, fail_after: int | None = None, rate: int = 24000) -> None:
        self.pieces, self.fail_after, self.rate, self.requests = pieces, fail_after, rate, []

    def synthesize(self, voice: str, text: str, emit, language=None, cancelled=None) -> None:
        self.requests.append((voice, text))
        for i in range(self.pieces):
            if cancelled is not None and cancelled():
                return
            if self.fail_after is not None and i == self.fail_after:
                raise SpeechServiceError("connection reset")
            emit(np.full(2400, 0.1 * (i + 1), np.float32), self.rate)


def _tts(speech) -> tuple:
    handler = adapted_tts.HandlerTTSInterruptible()
    handler.da_speech = speech
    handler.sample_rate = 24000
    edge = []
    handler.da_pool = None
    handler._synthesize = lambda text, voice=None: edge.append((text, voice)) or np.ones((1, 10), np.float32)
    return handler, edge


def test_cloned_voice_streams_from_the_speech_service() -> None:
    speech = FakeCloneSpeech(pieces=3)
    handler, edge = _tts(speech)
    out = []
    handler._speak_uncached("你好。", out.append, (CLONE, "+0%", "+0Hz"), hedge=True)
    assert speech.requests == [(CLONE[len("clone:"):], "你好。")]
    assert [piece.shape for piece in out] == [(1, 2400)] * 3 and edge == []


def test_cloned_voice_resamples_to_the_output_rate() -> None:
    handler, _ = _tts(FakeCloneSpeech(pieces=1, rate=48000))
    out = []
    handler._speak_uncached("hi", out.append, (CLONE, "+0%", "+0Hz"), hedge=False)
    assert out[0].shape == (1, 1200)


def test_edge_speaks_a_sentence_the_service_could_not_start() -> None:
    handler, edge = _tts(FakeCloneSpeech(pieces=2, fail_after=0))
    out = []
    handler._speak_uncached("你好。", out.append, (CLONE, "+0%", "+0Hz"), hedge=False)
    assert edge == [("你好。", None)] and len(out) == 1  # the configured Edge voice


def test_an_interrupted_reply_stops_the_cloned_voice_without_falling_back() -> None:
    handler, edge = _tts(FakeCloneSpeech(pieces=5))
    out = []
    handler._speak_uncached("你好。", out.append, (CLONE, "+0%", "+0Hz"), hedge=False, cancelled=lambda: len(out) >= 2)
    assert len(out) == 2 and edge == []


def test_a_sentence_cut_off_midway_is_not_repeated_in_another_voice() -> None:
    handler, edge = _tts(FakeCloneSpeech(pieces=3, fail_after=1))
    out = []
    with pytest.raises(SpeechServiceError):
        handler._speak_uncached("你好。", out.append, (CLONE, "+0%", "+0Hz"), hedge=False)
    assert len(out) == 1 and edge == []


class _Service(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers["Authorization"] != "Bearer token":
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/v1/asr":
            reply = json.dumps({"text": f" {len(body) // 4} samples "}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)
        elif self.path == "/v1/tts":
            voice = json.loads(body)["voice"]
            if voice not in ("known", "empty", "truncated", "endless"):
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("X-Sample-Rate", "22050")
            if voice == "truncated":  # chunked, and the service dies in the middle of a chunk
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"4000\r\n" + b"\0" * 100)
                return
            self.end_headers()
            if voice == "known":
                self.wfile.write(np.arange(5000, dtype="<f4").tobytes() + b"\0\0")  # a torn trailing sample
            elif voice == "endless":
                try:
                    for _ in range(500):
                        self.wfile.write(np.zeros(2400, "<f4").tobytes())
                        self.wfile.flush()
                        time.sleep(0.01)
                except OSError:
                    self.server.client_left.set()  # what the speech service sees when a reply is interrupted


@pytest.fixture
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    server.client_left = threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", server
    server.shutdown()


def test_client_round_trips_with_the_service(service) -> None:
    service, _ = service
    client = SpeechClient(service, "token", timeout_s=2)
    assert client.transcribe(np.zeros(1600, np.float32)) == "1600 samples"
    pieces = []
    client.synthesize("known", "hi", lambda audio, rate: pieces.append((len(audio), rate)))
    assert sum(n for n, _ in pieces) == 5000 and {rate for _, rate in pieces} == {22050}
    with pytest.raises(VoiceNotFound):
        client.synthesize("unknown", "hi", lambda *_: None)
    with pytest.raises(SpeechServiceError):
        SpeechClient(service, "wrong", timeout_s=2).transcribe(np.zeros(16, np.float32))
    with pytest.raises(SpeechServiceError):
        SpeechClient("http://127.0.0.1:9", "token", timeout_s=1).transcribe(np.zeros(16, np.float32))


def test_client_needs_both_url_and_token(monkeypatch) -> None:
    monkeypatch.setenv("SPEECH_TOKEN", "t")
    assert SpeechClient.from_config("", "SPEECH_TOKEN", 1) is None
    assert SpeechClient.from_config("http://x", "MISSING_TOKEN", 1) is None
    assert SpeechClient.from_config("http://x/", "SPEECH_TOKEN", 1).url == "http://x"


@pytest.mark.parametrize("voice", ["empty", "truncated"])
def test_a_stream_without_audio_or_cut_short_is_a_failure(service, voice: str) -> None:
    # so the TTS handler falls back to Edge instead of staying silent
    with pytest.raises(SpeechServiceError):
        SpeechClient(service[0], "token", timeout_s=2).synthesize(voice, "hi", lambda *_: None)


def test_cancelling_closes_the_stream_so_the_service_stops(service) -> None:
    url, server = service
    pieces = []
    SpeechClient(url, "token", timeout_s=2).synthesize("endless", "hi", lambda audio, rate: pieces.append(audio),
                                                       cancelled=lambda: len(pieces) >= 3)
    assert len(pieces) == 3
    assert server.client_left.wait(3)
