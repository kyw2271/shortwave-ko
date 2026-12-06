# Shortwave Radio → Real-time Korean Subtitles

Public SDR receivers from `receiverbook.de` (**KiwiSDR · WebSDR**) let you listen to
shortwave broadcasts — this web dashboard shows the **original audio alongside a live
Korean translation**.

- 🎧 **Original audio** — hear the broadcast as-is while reading
- 📝 **Source + Korean subtitles** — Whisper transcription → local LLM translation
- 📡 **Frequency scan** — sweep a band, find strong signals, tune in instantly

```
                ┌─ KiwiSDR ─ kiwirecorder.py ─┐
receiverbook ───┤                              ├─► audio ─► web playback
                └─ WebSDR ─ headless Chrome ──┘      │
                                                     ▼
                                     mlx-whisper (Whisper large-v3-turbo)
                                                     │  source text + auto language
                                                     ▼
                                     Ollama (gemma4:e4b) ─► Korean translation
```

## Two reception paths

| Source | Method | Signal level |
|---|---|---|
| **KiwiSDR** | Official Python client `kiwirecorder.py`, server-side demodulated audio | Real **RSSI dBm** |
| **WebSDR** | Official web client in **headless Chrome**, PCM tapped from Web Audio and forwarded over WebSocket | Page **S-meter** |

> WebSDR does not publish its audio protocol, so we run the receiver's own official
> web client instead of reimplementing it. Check each receiver operator's terms;
> commercial / bulk use requires asking the operator.

## Requirements

- macOS (Apple Silicon recommended) — `mlx-whisper` uses GPU / Neural Engine
- Python 3.12
- **Google Chrome** (for WebSDR capture)
- [Ollama](https://ollama.com) + a translation model

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
ollama pull gemma4:e4b
```

The KiwiSDR official client is vendored at `kiwiclient/`.
(To fetch it fresh, see <https://github.com/jks-prv/kiwiclient>.)

## Run the dashboard

```bash
.venv/bin/python server.py           # http://127.0.0.1:8765
.venv/bin/python server.py --open    # auto-open browser
```

1. Pick **source** — KiwiSDR or WebSDR (preset buttons fill in the server)
2. Enter **frequency (kHz)** and mode (AM, etc.) — unknown? use **Frequency scan** first
3. **Start** → audio starts immediately; subtitle cards appear a moment later
4. `🔊 Original audio` toggle + volume control

### Frequency scan

Choose **band + step** and press `Start scan`. Frequencies are stepped one at a time,
signal strength measured, and results shown **sorted strongest first**. Click a row to
drop its frequency into the tuning field, then **Start**. Progress bar + **Stop** included.

- KiwiSDR: real dBm (e.g. `-70 dBm` strong, `-100 dBm` noise)
- WebSDR: S-meter value (higher = stronger)

> Scanning can't run while receiving (public-server single-connection etiquette).

## CLI usage

Record → transcribe → translate without the dashboard:

```bash
# 45s recording → transcribe → Korean
.venv/bin/python swtranslate.py --preset germany --freq 17650 --seconds 45

# repeat (near real-time)
.venv/bin/python swtranslate.py --preset germany --freq 17650 --seconds 25 --loop

# process an existing wav
.venv/bin/python swtranslate.py --wav rec/myclip.wav

# save results as JSONL
.venv/bin/python swtranslate.py --preset germany --freq 9650 --save out.jsonl
```

Frequency scan only:

```bash
.venv/bin/python scan.py --preset germany
.venv/bin/python scan.py --preset germany --band 19m
.venv/bin/python scan.py --preset germany --freqs 9650,11640,15250,17650
```

### Main options

| Option | Description |
|---|---|
| `--preset` | Built-in receiver (`--list-presets`) |
| `--server`, `--port` | Direct address (e.g. `kiwisdr-dk0ffo.hamspirit.de`, `8073`) |
| `--freq` | Frequency in kHz (e.g. `17650`) |
| `--mode` | `am` (broadcast default), `usb`, `lsb`, `cw` … |
| `--seconds` | Chunk length (default 30s) |
| `--loop` | Repeat record→translate |
| `--lang` | Force source language (`zh`, `ja`, `ru` …); default auto |
| `--whisper-model` | Default `mlx-community/whisper-large-v3-turbo` |
| `--llm` | Default `gemma4:e4b` (Ollama) |
| `--save` | Save results as JSONL |

## Implementation notes

### KiwiSDR

`kiwirecorder.py` runs without `--tlimit`, appending to an incremental WAV; we tail the
file end. Signal strength uses stdout `RSSI: -xx.x`.
(Audio dBFS is meaningless here — AGC normalizes it to ~constant.)

### WebSDR

`playwright` launches Chrome headless; a `createScriptProcessor` node is inserted into
the page `AudioContext`, PCM forwarded to `ws://127.0.0.1:8765/ws/audio`.
A local page → `127.0.0.1` WebSocket would otherwise be blocked; solved with:

```
--disable-features=LocalNetworkAccessChecks
```

### Real-time pipeline

Reception/playback thread and recognition/translation thread are separate. Original
audio plays uninterrupted; subtitles appear in fixed-length chunks (default 25s), slightly
delayed.

## Limitations & tips

- **Shortwave is noisy.** Fading, interference, music → Whisper may drop or mis-transcribe
  parts; translation prompt accounts for it, but not 100% accurate.
- **News/talk works better than music.** Song lyrics transcribe poorly.
- **Frequencies vary by time of day.** Check broadcast schedules and actual propagation.
- **Latency**: ~30–40s with 25s chunks. Smaller chunks are faster but lower quality.
- **Language detection** needs ~30s; force `--lang` when short.
- Some receivers are busy / reject connections. Try another.

## Public receiver etiquette (important)

- receiverbook.de is a **directory of receivers**, not an audio provider. Follow each
  operator's rules.
- If a receiver says "Ask before tuning", ask first.
- Many servers limit concurrent connections. **One connection at a time**; don't reconnect
  in rapid bursts.
- Commercial / bulk automated reception → contact the operator.

## File layout

```
server.py         FastAPI + WebSocket dashboard server
engine.py         Reception, audio fan-out, transcription/translation, scan engine
swtranslate.py    CLI pipeline (record → transcribe → translate)
scan.py           CLI frequency scan (RSSI)
static/           Dashboard frontend (HTML/CSS/JS)
kiwiclient/       KiwiSDR official Python client
rec/              Temp recording / scan files (git-ignored)
```

## References

- KiwiSDR control / recording: <https://github.com/jks-prv/kiwiclient>
- Receiver directory: <https://www.receiverbook.de>
- Whisper: <https://github.com/openai/whisper> / mlx-whisper
- Ollama: <https://ollama.com>

---

**한국어 문서:** [README.md](README.md)
