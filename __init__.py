"""Aniwaffle (Waffle TTS) as a Hermes text-to-speech provider: ``tts.provider: aniwaffle``.

Whole replies go to ``POST /v1/tts`` and are written as WAV; voice mode streams each sentence
over the ``/v1/tts/stream`` WebSocket as raw PCM. Waffle rejects a request whose tags are
invalid, which would make the line silent, so every text passes through ``waffle_text`` first.
"""

from __future__ import annotations

import base64
import json
import os
import re
import struct
import wave
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlsplit

import httpx
from websockets.sync.client import connect

from agent.secret_scope import get_secret
from agent.tts_provider import TTSProvider

KEY_ENV = "ANIWAFFLE_API_KEY"
KEYS_URL = "https://aniwaffle.com/app/keys"
DEFAULT_BASE_URL = "https://aniwaffle.com"
DEFAULT_VOICE = "builtin_voice_062"  # Nagi, a built-in voice every workspace can use
DEFAULT_FORMAT = "pcm_24000"
PCM_FORMATS = ("pcm_24000", "pcm_44100", "pcm_48000")
# POST /v1/tts answers once the whole utterance is generated.
HTTP_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
STREAM_IDLE_SECONDS = 60.0

_POSITION = ("center", "left:near", "left:far", "right:near", "right:far")  # Waffle ASMR only
_TWO_CHANNELS = ("waffle:1.0-asmr", "waffle:0.1-stereo-preview")  # Waffle ASMR, and its earlier ID
_EMOTION = ("happy", "sad", "angry", "afraid", "disgusted", "surprised", "embarrassed", "aroused")
_DELIVERY = ("whispering", "shouting")
_SOUNDS = frozenset({"sighing", "gasping", "sniffing", "laughing", "groaning", "crying", "coughing", "panting", "licking"})
# aroused, panting and licking need a workspace setting; Aniwaffle decides whether the key may use them.
# Span nesting order, outside to inside: position, emotion, delivery.
_RANK = {**dict.fromkeys(_POSITION, 0), **dict.fromkeys(_EMOTION, 1), **dict.fromkeys(_DELIVERY, 2)}
_TOKEN = re.compile(
    r"(?P<escaped>\\[\\\[\]<>])"
    # What Hermes's speech normaliser leaves of a closing tag: </happy> -> "< >", </left:near> -> "<: near>".
    r"|(?P<mangled><\s*(?::\s*(?:near|far)\s*)?>)"
    r"|<(?P<close>/?)(?P<tag>[A-Za-z][\w:.-]{0,40})\s*/?>"
    r"|\[(?P<bracket>[^\[\]\n]{0,40})\]"
    r"|(?P<literal>[\\\[<])"
)
# A text of only spans has nothing to speak (sounds do count).
_SPANS = re.compile(r"</?[\w:]+>")


def waffle_text(text: str, stereo: bool = False) -> str:
    """Keep valid Waffle tags, drop other markup, escape literals and balance every span.

    Repairs closing tags mangled by Hermes's normaliser, writes kept tags in their plain form,
    closes spans left open (a sentence cut from a longer span), and drops tags in the wrong nesting
    order, position tags outside Waffle ASMR and bracketed directions such as [happy], since
    brackets are for sounds only. Returns "" when nothing speakable is left.
    """
    def usable(tag: Optional[str]) -> bool:  # a span tag this model accepts
        rank = _RANK.get(tag)
        return rank is not None and (stereo or rank > 0)

    stack: list[tuple[str, bool]] = []  # open spans as (tag, kept)

    def token(m: re.Match) -> str:
        if m["escaped"]:
            return m["escaped"]
        if m["literal"]:
            return "\\" + m["literal"]
        if m["bracket"] is not None:
            return m[0] if m["bracket"] in _SOUNDS else ""
        tag = m["tag"]
        if m["mangled"] is not None or m["close"]:
            if stack and (tag is None or stack[-1][0] == tag):
                name, kept = stack.pop()
                return f"</{name}>" if kept else ""
            return ""
        rank = _RANK.get(tag)
        if rank is None:
            return ""
        kept = usable(tag) and all(_RANK[name] < rank for name, k in stack if k)
        stack.append((tag, kept))
        return f"<{tag}>" if kept else ""  # plain form: Waffle rejects <happy > and <happy/>

    out = _TOKEN.sub(token, text.strip()) + "".join(f"</{name}>" for name, kept in reversed(stack) if kept)
    return out.strip() if _SPANS.sub("", out).strip() else ""


class AniwaffleTTS(TTSProvider):
    """Waffle voices; ``tts.voice`` is a voice ID from ``GET /v1/voices`` and ``tts.model`` a Waffle model."""

    def __init__(self, get_setting: Optional[Callable[[str, Any], Any]] = None):
        self._get_setting = get_setting

    @property
    def name(self) -> str:
        return "aniwaffle"

    @property
    def display_name(self) -> str:
        return "Aniwaffle"

    @property
    def voice_compatible(self) -> bool:
        return True  # Hermes converts the WAV to mono Opus for voice notes

    @property
    def streams_pcm(self) -> bool:
        # Under plugins.isolation: host, stream() runs in the plugin host process and Hermes cannot
        # iterate its generator, so voice mode keeps per-sentence synthesize() there.
        return os.environ.get("HERMES_PLUGIN_HOST_PROCESS") != "1"

    @property
    def stream_sample_rate(self) -> int:
        return int(self._format().rsplit("_", 1)[1])

    def is_available(self) -> bool:
        try:
            return bool(get_secret(KEY_ENV))
        except Exception:  # a profile-scope refusal reads as "not configured"
            return False

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "paid",
            "tag": "Japanese-first anime-style voices with emotion and sound tags",
            "env_vars": [{"key": KEY_ENV, "prompt": "Aniwaffle API key", "url": KEYS_URL}],
        }

    def default_voice(self) -> Optional[str]:
        return DEFAULT_VOICE

    def list_voices(self) -> list[dict[str, Any]]:
        response = httpx.get(f"{self._base_url()}/v1/voices", headers=self._headers(), timeout=30)
        _raise_for_error(response)
        voices = response.json().get("voices", [])
        return [{"id": v["id"], "display": v.get("name") or v["id"]} for v in voices]

    def synthesize(
        self, text: str, output_path: str, *, voice: Optional[str] = None, model: Optional[str] = None,
        speed: Optional[float] = None, format: str = "mp3", **extra: Any,
    ) -> str:
        """Write WAV beside *output_path* (Waffle returns PCM; Hermes converts it to Opus when ffmpeg is installed)."""
        body = self._request(text, voice, model)
        response = httpx.post(
            f"{self._base_url()}/v1/tts", json=body, headers=self._headers(), timeout=HTTP_TIMEOUT)
        _raise_for_error(response)
        delivered = response.headers.get("X-Audio-Format") or body["output_format"]
        path = Path(output_path).with_suffix(".wav")
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(2 if response.headers.get("X-Audio-Channels") == "2" else 1)
            wav.setsampwidth(2)
            wav.setframerate(int(delivered.rsplit("_", 1)[1]))
            wav.writeframes(response.content)
        return str(path)

    def stream(
        self, text: str, *, voice: Optional[str] = None, model: Optional[str] = None,
        format: str = "pcm", **extra: Any,
    ) -> Iterator[bytes]:
        """Yield 16-bit mono PCM at ``stream_sample_rate`` while the sentence is generated.

        One WebSocket per call and no shared state, so Hermes may run several at once.
        Waffle ASMR audio is mixed down to mono, since Hermes's streaming path is mono.
        """
        if format != "pcm":
            raise NotImplementedError("Aniwaffle streams raw PCM only; use synthesize() for files")
        try:
            request = self._request(text, voice, model)
        except ValueError:
            return  # nothing speakable in this sentence
        spoken = request.pop("text")
        url = "ws" + self._base_url()[4:] + "/v1/tts/stream"  # http(s):// -> ws(s)://
        with connect(url, additional_headers=self._headers(), open_timeout=10, max_size=None) as ws:
            for event in ({"event": "start", "request": request}, {"event": "text", "text": spoken},
                          {"event": "stop"}):
                ws.send(json.dumps(event))
            pending = b""  # a chunk boundary can fall inside a sample frame
            while True:
                event = json.loads(ws.recv(timeout=STREAM_IDLE_SECONDS))
                kind = event.get("event")
                if kind == "audio":
                    channels = event.get("channels") or 1
                    pcm = pending + base64.b64decode(event["audio"])
                    whole = len(pcm) - len(pcm) % (2 * channels)
                    pcm, pending = pcm[:whole], pcm[whole:]
                    if pcm:
                        yield _to_mono(pcm) if channels == 2 else pcm
                elif kind == "error":
                    raise RuntimeError(f"Aniwaffle stream failed: {event.get('code')}: {event.get('detail') or ''} "
                                       f"(request {event.get('request_id')})")
                elif kind == "finish":
                    return

    def _request(self, text: str, voice: Optional[str], model: Optional[str]) -> dict[str, Any]:
        spoken = waffle_text(text or "", stereo=model in _TWO_CHANNELS)
        if not spoken:
            raise ValueError("Nothing to speak after removing markup Aniwaffle cannot read")
        body = {"text": spoken, "voice_id": voice or DEFAULT_VOICE, "output_format": self._format()}
        if model:
            body["model"] = model  # omitted: the workspace default (Mono Flash on Free, Mono on paid plans)
        return body

    def _headers(self) -> dict[str, str]:
        try:
            key = get_secret(KEY_ENV)
        except Exception:
            key = None
        if not key:
            raise RuntimeError(f"{KEY_ENV} is not set; create a key at {KEYS_URL}")
        return {"Authorization": f"Bearer {key}"}

    def _setting(self, key: str, default: str) -> str:
        try:
            value = self._get_setting(key, default) if self._get_setting else default
        except Exception:
            value = default
        return value.strip() if isinstance(value, str) and value.strip() else default

    def _format(self) -> str:
        value = self._setting("output_format", DEFAULT_FORMAT)
        return value if value in PCM_FORMATS else DEFAULT_FORMAT

    def _base_url(self) -> str:
        url = self._setting("base_url", DEFAULT_BASE_URL).rstrip("/")
        parts = urlsplit(url)
        # The API key goes to this host: https only, plain http just for a local test server.
        local = parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")
        if parts.scheme != "https" and not local:
            raise ValueError(f"Aniwaffle base_url must be an https:// URL, got scheme {parts.scheme!r}")
        return url


def _to_mono(stereo: bytes) -> bytes:
    """Average interleaved 16-bit little-endian L/R frames into mono."""
    frames = struct.iter_unpack("<hh", stereo)
    return struct.pack(f"<{len(stereo) // 4}h", *((left + right) // 2 for left, right in frames))


def _raise_for_error(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    try:
        error = response.json()
    except ValueError:
        error = {"detail": response.text[:200]}
    hint = {401: f" Check {KEY_ENV}.",
            402: " Check your credits. A Free request is capped at 500 characters: "
                 "run `hermes config set tts.aniwaffle.max_text_length 450`.",
            }.get(response.status_code, "")
    retry = f" Retry after {response.headers['Retry-After']} s." if "Retry-After" in response.headers else ""
    raise RuntimeError(f"Aniwaffle TTS failed ({response.status_code} {error.get('code', 'error')}): "
                       f"{error.get('detail') or ''}{hint}{retry} (request {response.headers.get('X-Request-Id')})")


def register(ctx) -> None:
    reader = getattr(ctx, "get_config", None)
    get_setting = (lambda key, default: reader(key, default=default)) if callable(reader) else None
    ctx.register_tts_provider(AniwaffleTTS(get_setting))
