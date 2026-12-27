# hermes-aniwaffle

[Aniwaffle](https://aniwaffle.com?utm_source=github&utm_medium=referral&utm_campaign=integration-hermes-en) text-to-speech as a [Hermes Agent](https://github.com/NousResearch/hermes-agent) speech provider. Aniwaffle's Waffle models speak Japanese-first, anime-style voices and take inline emotion, delivery and sound tags.

- **Replies and voice notes**: `text_to_speech` and read-aloud get a WAV file. When ffmpeg is installed, Hermes delivers it as a mono Opus voice note (48 kbps).
- **Voice mode**: each sentence streams over Aniwaffle's WebSocket as raw PCM, so playback starts before the sentence is fully generated.
- **Tags**: valid Waffle tags in the reply are kept; markup Aniwaffle cannot read is removed and open spans are closed, so common tag mistakes do not get a line rejected and left silent (see [Tags](#tags)).

The plugin registers one TTS provider, `aniwaffle`. It adds no tools, hooks or Python dependencies (it uses the `httpx` and `websockets` that Hermes ships). Maintained by the Aniwaffle team.

## Demo

https://github.com/user-attachments/assets/baf794dc-3518-4de1-ba92-a6213f73658b

Hermes 1.0.8 in voice mode, in real time (unmute the player). The messages are typed, GPT-4.1 writes the replies, and Aniwaffle speaks them with the default voice, Nagi.

## Install

From the plugin catalog:

```bash
hermes plugins install aniwaffle --enable
```

Or from this repository:

```bash
hermes plugins install NaryaAI/hermes-aniwaffle --enable
```

Then select the provider and add your key (create one under **API keys** in Aniwaffle Studio):

```bash
hermes config set tts.provider aniwaffle
echo 'ANIWAFFLE_API_KEY=<your Aniwaffle API key>' >> ~/.hermes/.env
```

`hermes tools` lists the provider as **Aniwaffle** and prompts for the key. Requires Hermes 0.21.6 or newer. Tested with Hermes 1.0.8. In the Hermes terminal, `/voice on` and then `/voice tts` make it speak its replies; Hermes also needs a speech-to-text provider before it turns voice mode on.

On the Free plan, Aniwaffle accepts at most 500 characters per request, and Hermes sends a plugin provider up to 4,000. Lower the cap so longer replies are split instead of rejected:

```bash
hermes config set tts.aniwaffle.max_text_length 450
```

Under `plugins.isolation: host`, voice mode speaks each sentence as a whole file instead of streaming it, because Hermes cannot stream audio out of the plugin host process.

## Configure

```yaml
tts:
  provider: aniwaffle
  voice: builtin_voice_062          # optional; Nagi, a built-in voice, is the default
  model: waffle:0.1-flash-preview   # optional; omit for your workspace's default
```

To set the voice or model from the command line, add `--force`. Without it, Hermes 1.0.8 answers that `tts.voice` and `tts.model` are not recognized keys and saves nothing. The plugin reads both.

```bash
hermes config set --force tts.voice builtin_voice_062
hermes config set --force tts.model waffle:0.1-flash-preview
```

| `tts.model` | Notes |
| --- | --- |
| `waffle:0.1-preview` | Waffle Mono, the default on paid plans. |
| `waffle:0.1-flash-preview` | Waffle Mono Flash, the default on Free: fastest to start speaking and cheaper, with more restrained emotion. A good fit for voice mode. |
| `waffle:0.1-stereo-preview` | Waffle Stereo: two channels and position tags such as `<left:near>`. Hermes plays and delivers speech in mono: voice mode plays a mono mix, and whole replies become mono Opus when ffmpeg is installed. Only the WAV the plugin writes keeps both channels, so the positioning does not reach the listener. |

Every voice works with every model. `tts.voice` takes any voice ID from `GET /v1/voices` (built-in voices and your workspace's own). Before commercial use, check both your [plan](https://aniwaffle.com/pricing?utm_source=github&utm_medium=referral&utm_campaign=integration-hermes-en) (Free is for personal use) and the voice's `commercial_use` flag there. `tts.speed` is ignored: Aniwaffle has no speed control.

Plugin settings (`hermes plugins config aniwaffle`, or the plugin's page in Desktop settings):

| Setting | Default | Effect |
| --- | --- | --- |
| `base_url` | `https://aniwaffle.com` | Use `https://jp.aniwaffle.com` for listeners in Japan. Must be `https`. |
| `output_format` | `pcm_24000` | PCM sample rate requested from Aniwaffle, for the WAV file and for streaming: `pcm_24000`, `pcm_44100` or `pcm_48000`. |

## Tags

Write tags in the reply (for example through your persona or system prompt):

```text
<happy>Welcome back!</happy> [laughing] <whispering>I saved you a seat.</whispering>
```

- Emotion spans: `<happy>`, `<sad>`, `<angry>`, `<afraid>`, `<disgusted>`, `<surprised>`, `<embarrassed>`.
- Delivery spans: `<whispering>`, `<shouting>`. Nest emotion outside delivery: `<happy><whispering>…</whispering></happy>`.
- Sounds: `[sighing]`, `[gasping]`, `[sniffing]`, `[laughing]`, `[groaning]`, `[crying]`, `[coughing]`.
- Position spans need Waffle Stereo: `<center>`, `<left:near>`, `<left:far>`, `<right:near>`, `<right:far>`.

Square brackets are for sounds only: `[happy]` is removed, so write `<happy>…</happy>`.

Aniwaffle rejects a whole request when a tag is unknown, unclosed or nested in the wrong order, so the plugin cleans every text before sending it:

- Hermes's speech text cleanup turns closing tags such as `</happy>` into `< >`; the plugin restores them.
- Spans left open are closed at the end of the text, and stray closing tags are dropped. Kept tags are written in their plain form (`<happy >` and `<happy/>` become `<happy>`).
- Unknown tags (`[笑]`, `<b>`, `[face:joy]`), position tags outside Waffle Stereo, and bracketed directions such as `[happy]` are removed. A literal `<`, `[` or `\` is escaped.
- A text left with only emotion, delivery or position spans is not sent.

In voice mode Hermes cuts a reply into sentences at `.`, `!` or `?` followed by a space before the provider sees it, and each sentence is its own request. A span covering several such sentences colors only the first one. Japanese text is not cut at `。` or `！`, so a span across Japanese sentences keeps working.

## Disclosure

The plugin sends the text being spoken, the voice ID, the model and your `ANIWAFFLE_API_KEY` (as an `Authorization: Bearer` header) to `aniwaffle.com`, or to the `base_url` you set, and receives the audio. Speech is billed to the key's Aniwaffle workspace. Aniwaffle can keep generated audio in the workspace's history in Studio. Audio files are written to Hermes's audio cache. `list_voices()` reads the workspace's voice list from the same host. The plugin reads the key only through Hermes's secret scope, does not log the text or the key, runs no shell commands, starts no background processes and sends no telemetry.

## Tests

Offline, with the Python of a Hermes install:

```bash
<hermes-venv>/bin/python -m unittest discover -s tests
```

## License

BSD-2-Clause. See [LICENSE](LICENSE).
