"""Offline tests for the Aniwaffle provider: no key, no network.

Run with the Python of a Hermes install (the plugin imports Hermes's provider ABC):

    <hermes-venv>/bin/python -m unittest discover -s tests
"""

import base64
import importlib.util
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import httpx

try:
    from speech.synthesis.text_normalize import prepare_spoken_text
except ImportError:  # Hermes releases before the speech package
    from tools.tts_text_normalize import prepare_spoken_text

_spec = importlib.util.spec_from_file_location("aniwaffle", Path(__file__).resolve().parents[1] / "__init__.py")
aw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(aw)
waffle_text = aw.waffle_text

TAGGED = "<happy>嬉しい！</happy> [laughing] <whispering>秘密だよ。</whispering>"


class WaffleTextTest(unittest.TestCase):
    def test_valid_tags_pass_through(self):
        self.assertEqual(waffle_text(TAGGED), TAGGED)
        self.assertEqual(waffle_text("<happy>おはよう！</happy> <sad>雨だね。</sad>"), "<happy>おはよう！</happy> <sad>雨だね。</sad>")

    def test_tags_survive_hermes_speech_normaliser(self):
        # Hermes cleans every spoken text first and turns </happy> into "< >".
        self.assertEqual(waffle_text(prepare_spoken_text(TAGGED)), TAGGED)
        stereo = "<left:near><happy>Over here.</happy></left:near>"
        self.assertEqual(waffle_text(prepare_spoken_text(stereo), stereo=True), stereo)

    def test_span_cut_by_sentence_split_is_balanced(self):
        self.assertEqual(waffle_text("<happy>Hi there. "), "<happy>Hi there.</happy>")
        self.assertEqual(waffle_text("How are you?</happy>"), "How are you?")

    def test_markup_waffle_rejects_is_dropped(self):
        self.assertEqual(waffle_text("[笑]はい [face:joy]<b>そう</b>"), "はい そう")
        self.assertEqual(waffle_text("<happy>はい。</happy>[sad]いいえ。"), "<happy>はい。</happy>いいえ。")
        self.assertEqual(waffle_text("[happy] おはよう！ [whispering] 秘密。"), "おはよう！  秘密。")
        self.assertEqual(waffle_text("<left:near>Over here.</left:near>"), "Over here.")
        self.assertEqual(waffle_text("<whispering><happy>x</happy></whispering>"), "<whispering>x</whispering>")
        self.assertEqual(waffle_text("<happy >はい</happy >"), "<happy>はい</happy>")
        self.assertEqual(waffle_text("<happy/>はい"), "<happy>はい</happy>")

    def test_stereo_position_tags(self):
        self.assertEqual(waffle_text("<right:far>Over here!</right:far>", stereo=True), "<right:far>Over here!</right:far>")
        self.assertEqual(waffle_text("[right:far] Over here!", stereo=True), "Over here!")

    def test_tags_that_need_a_workspace_setting_are_sent(self):
        # Aniwaffle decides whether the key may use them.
        text = "<aroused>Hi there.</aroused> [panting] [licking]"
        self.assertEqual(waffle_text(prepare_spoken_text(text)), text)

    def test_literals_are_escaped(self):
        self.assertEqual(waffle_text("3 < 5 a\\b"), "3 \\< 5 a\\\\b")
        self.assertEqual(waffle_text("Press \\[Enter\\]"), "Press \\[Enter\\]")

    def test_nothing_speakable(self):
        self.assertEqual(waffle_text("[笑]"), "")
        self.assertEqual(waffle_text("[happy]"), "")
        self.assertEqual(waffle_text("<happy></happy>"), "")
        self.assertEqual(waffle_text("[laughing]"), "[laughing]")


class FakeSocket:
    def __init__(self, events):
        self.events, self.sent = [json.dumps(e) for e in events], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send(self, message):
        self.sent.append(json.loads(message))

    def recv(self, timeout=None):
        return self.events.pop(0)


def audio(data, **extra):
    return {"event": "audio", "seq": 1, "format": "pcm_24000", "audio": base64.b64encode(data).decode(), **extra}


@mock.patch.dict(os.environ, {"ANIWAFFLE_API_KEY": "test-key"})
class ProviderTest(unittest.TestCase):
    def provider(self, **settings):
        return aw.AniwaffleTTS(lambda key, default: settings.get(key, default))

    def post(self, status=200, content=b"\x01\x00\x02\x00", headers=None):
        calls = []

        def fake_post(url, **kwargs):
            calls.append({"url": url, **kwargs})
            return httpx.Response(status, content=content, headers=headers or {}, request=httpx.Request("POST", url))
        return calls, mock.patch.object(aw.httpx, "post", fake_post)

    def test_synthesize_writes_wav(self):
        calls, patch = self.post(headers={"X-Audio-Format": "pcm_24000", "X-Audio-Channels": "1"})
        with patch, tempfile.TemporaryDirectory() as tmp:
            path = self.provider().synthesize("<happy>こんにちは</happy>", str(Path(tmp) / "a.mp3"), format="mp3")
            self.assertTrue(path.endswith("a.wav"))
            with wave.open(path) as wav:
                self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getnframes()), (24000, 1, 2))
        self.assertEqual(calls[0]["url"], "https://aniwaffle.com/v1/tts")
        self.assertEqual(calls[0]["headers"], {"Authorization": "Bearer test-key"})
        self.assertEqual(calls[0]["json"], {
            "text": "<happy>こんにちは</happy>", "voice_id": "builtin_voice_062", "output_format": "pcm_24000"})

    def test_synthesize_uses_settings_model_and_channels(self):
        calls, patch = self.post(headers={"X-Audio-Format": "pcm_48000", "X-Audio-Channels": "2"})
        provider = self.provider(base_url="https://jp.aniwaffle.com/", output_format="pcm_48000")
        with patch, tempfile.TemporaryDirectory() as tmp:
            path = provider.synthesize("<left:near>Hi</left:near>", str(Path(tmp) / "a.wav"),
                                       voice="v1", model="waffle:0.1-stereo-preview")
            with wave.open(path) as wav:
                self.assertEqual((wav.getframerate(), wav.getnchannels()), (48000, 2))
        self.assertEqual(calls[0]["url"], "https://jp.aniwaffle.com/v1/tts")
        self.assertEqual(calls[0]["json"], {"text": "<left:near>Hi</left:near>", "voice_id": "v1",
                                            "output_format": "pcm_48000", "model": "waffle:0.1-stereo-preview"})

    def test_api_error_names_the_code(self):
        _, patch = self.post(400, json.dumps({"code": "invalid_voice", "detail": "No such voice"}).encode())
        with patch, self.assertRaisesRegex(RuntimeError, "invalid_voice.*No such voice"):
            self.provider().synthesize("はい", "/tmp/unused.wav")

    def test_rate_limit_error_carries_retry_after(self):
        _, patch = self.post(429, json.dumps({"code": "rate_limited", "retryable": True}).encode(),
                             headers={"Retry-After": "3", "X-Request-Id": "req_1"})
        with patch, self.assertRaisesRegex(RuntimeError, r"429 rate_limited.*Retry after 3 s.*req_1"):
            self.provider().synthesize("はい", "/tmp/unused.wav")

    def test_long_text_on_free_says_how_to_fix_it(self):
        _, patch = self.post(402, json.dumps({"code": "insufficient_credit"}).encode())
        with patch, self.assertRaisesRegex(RuntimeError, "max_text_length 450"):
            self.provider().synthesize("はい", "/tmp/unused.wav")

    def test_unknown_output_format_falls_back_to_pcm_24000(self):
        calls, patch = self.post(headers={"X-Audio-Format": "pcm_24000"})
        provider = self.provider(output_format="mp3_44100")
        with patch, tempfile.TemporaryDirectory() as tmp:
            provider.synthesize("はい", str(Path(tmp) / "a.wav"))
        self.assertEqual((calls[0]["json"]["output_format"], provider.stream_sample_rate), ("pcm_24000", 24000))

    def test_key_only_goes_to_https(self):
        with self.assertRaisesRegex(ValueError, "https"):
            self.provider(base_url="http://example.com").synthesize("はい", "/tmp/unused.wav")

    def test_stream_sends_one_request_and_keeps_frames_whole(self):
        socket = FakeSocket([audio(b"\x01\x02\x03"), audio(b"\x04"), {"event": "usage"}, {"event": "finish"}])
        with mock.patch.object(aw, "connect", return_value=socket) as connect:
            chunks = list(self.provider().stream("<happy>A。B。</happy>", model="waffle:0.1-flash-preview"))
        self.assertEqual(chunks, [b"\x01\x02", b"\x03\x04"])
        self.assertEqual(connect.call_args.args[0], "wss://aniwaffle.com/v1/tts/stream")
        self.assertEqual(socket.sent, [
            {"event": "start", "request": {"voice_id": "builtin_voice_062", "output_format": "pcm_24000",
                                           "model": "waffle:0.1-flash-preview"}},
            {"event": "text", "text": "<happy>A。B。</happy>"},
            {"event": "stop"}])

    def test_stream_mixes_stereo_down_to_mono(self):
        frames = b"".join(v.to_bytes(2, "little", signed=True) for v in (100, 300, -100, -300))
        for model in ("waffle:1.0-asmr", "waffle:0.1-stereo-preview"):  # the same model under both IDs
            socket = FakeSocket([audio(frames, channels=2), {"event": "finish"}])
            with mock.patch.object(aw, "connect", return_value=socket):
                pcm = b"".join(self.provider().stream("<left:near>Hi</left:near>", model=model))
            self.assertEqual(pcm, (200).to_bytes(2, "little", signed=True) + (-200).to_bytes(2, "little", signed=True))
            self.assertIn("<left:near>Hi</left:near>", str(socket.sent))

    def test_stream_error_event_raises(self):
        socket = FakeSocket([{"event": "error", "code": "invalid_request", "detail": "bad tag"}])
        with mock.patch.object(aw, "connect", return_value=socket):
            with self.assertRaisesRegex(RuntimeError, "invalid_request"):
                list(self.provider().stream("Hi"))

    def test_stream_is_pcm_only_and_skips_empty_text(self):
        with self.assertRaises(NotImplementedError):
            list(self.provider().stream("Hi", format="opus"))
        with mock.patch.object(aw, "connect") as connect:
            self.assertEqual(list(self.provider().stream("[笑]")), [])
        connect.assert_not_called()

    def test_register(self):
        ctx = mock.Mock(spec=["register_tts_provider", "get_config"])
        ctx.get_config.side_effect = lambda key, default=None: {"output_format": "pcm_44100"}.get(key, default)
        aw.register(ctx)
        provider = ctx.register_tts_provider.call_args.args[0]
        self.assertEqual((provider.name, provider.streams_pcm, provider.stream_sample_rate), ("aniwaffle", True, 44100))
        self.assertTrue(provider.is_available())
        with mock.patch.dict(os.environ, {"ANIWAFFLE_API_KEY": ""}):
            self.assertFalse(provider.is_available())
        with mock.patch.dict(os.environ, {"HERMES_PLUGIN_HOST_PROCESS": "1"}):
            self.assertFalse(provider.streams_pcm)  # Hermes cannot iterate a generator across the host boundary


if __name__ == "__main__":
    unittest.main()
