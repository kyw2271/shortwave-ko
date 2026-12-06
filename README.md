# 단파 라디오 실시간 한국어 자막 (Shortwave → Korean)

**English version:** [README.en.md](README.en.md)

`receiverbook.de` 에 모여 있는 공개 SDR 수신기(**KiwiSDR · WebSDR**)로 단파 방송을 받아,
**원음과 함께 한국어 자막을 실시간으로** 보여주는 웹 대시보드입니다.

- 🎧 **원음 재생** — 방송을 그대로 들으면서
- 📝 **원문 + 한국어 번역 자막** — Whisper 전사 → 로컬 LLM 번역
- 📡 **주파수 스캔** — 밴드를 훑어 신호가 강한 주파수를 찾아 바로 튜닝

```
              ┌─ KiwiSDR ─ kiwirecorder.py ─┐
receiverbook ─┤                              ├─► 오디오(원음) ─► 웹 재생
              └─ WebSDR ─ 헤드리스 Chrome ──┘        │
                                                    ▼
                                   mlx-whisper (Whisper large-v3-turbo)
                                                    │  원문 + 언어 자동 감지
                                                    ▼
                                   Ollama (gemma4:e4b) ─► 한국어 번역
```

## 두 가지 수신 방식

| 소스 | 방식 | 신호 세기 |
|---|---|---|
| **KiwiSDR** | 공식 파이썬 클라이언트 `kiwirecorder.py` 로 서버측 복조 오디오 수신 | 실제 **RSSI dBm** |
| **WebSDR** | 공식 웹 클라이언트를 **헤드리스 Chrome** 으로 열고, Web Audio 의 PCM 을 가로채 WebSocket 으로 전달 | 페이지 **S-meter** |

> WebSDR 은 오디오 프로토콜이 공개되어 있지 않아, 운영자가 배포하는 공식 웹 클라이언트를
> 그대로 실행하는 방식을 씁니다. 상업적/대량 사용은 각 수신기 운영자에게 문의하세요.

## 준비물

- macOS (Apple Silicon 권장) — `mlx-whisper` 가 GPU/Neural Engine 사용
- Python 3.12
- **Google Chrome** (WebSDR 캡처용)
- [Ollama](https://ollama.com) + 번역 모델

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
ollama pull gemma4:e4b
```

KiwiSDR 공식 클라이언트는 저장소에 `kiwiclient/` 로 포함되어 있습니다.
(직접 새로 받으려면 <https://github.com/jks-prv/kiwiclient>)

## 대시보드 실행

```bash
.venv/bin/python server.py           # http://127.0.0.1:8765
.venv/bin/python server.py --open    # 브라우저 자동 열기
```

1. **수신기 소스**에서 KiwiSDR 또는 WebSDR 선택 (프리셋 버튼으로 서버 자동 입력)
2. **주파수(kHz)** 와 모드(AM 등) 입력 — 모르면 아래 **주파수 스캔** 먼저
3. **수신 시작** → 원음이 바로 재생되고, 잠시 후 자막 카드가 쌓입니다
4. `🔊 원음` 토글로 소리를 끄거나 볼륨을 조절할 수 있습니다

### 주파수 스캔

패널에서 **밴드 + 간격**을 고르고 `스캔 시작` 을 누르면, 주파수를 하나씩 옮기며
신호 세기를 재고 **강한 순서대로 목록**을 보여줍니다. 항목을 누르면 주파수 입력칸에
값이 들어가므로 바로 `수신 시작` 하면 됩니다. 진행률과 `중지` 도 지원합니다.

- KiwiSDR: 실제 dBm (예: `-70 dBm` 강함, `-100 dBm` 잡음)
- WebSDR: S-meter 값 (높을수록 강함)

> 스캔은 수신과 동시에 할 수 없습니다(공개 서버 동시 접속 제한 예절).

## CLI 사용법

대시보드 없이 녹음 → 전사 → 번역만 할 수도 있습니다.

```bash
# 45초 녹음 → 전사 → 한국어 번역
.venv/bin/python swtranslate.py --preset germany --freq 17650 --seconds 45

# 반복 (실시간에 가깝게)
.venv/bin/python swtranslate.py --preset germany --freq 17650 --seconds 25 --loop

# 이미 받아둔 wav 파일만 처리
.venv/bin/python swtranslate.py --wav rec/myclip.wav

# 결과를 JSONL 로 저장
.venv/bin/python swtranslate.py --preset germany --freq 9650 --save out.jsonl
```

주파수 스캔만 CLI 로:

```bash
.venv/bin/python scan.py --preset germany
.venv/bin/python scan.py --preset germany --band 19m
.venv/bin/python scan.py --preset germany --freqs 9650,11640,15250,17650
```

### 주요 옵션

| 옵션 | 설명 |
|---|---|
| `--preset` | 미리 넣어둔 수신기 (`--list-presets` 로 확인) |
| `--server`, `--port` | 직접 지정 (예: `kiwisdr-dk0ffo.hamspirit.de`, `8073`) |
| `--freq` | 주파수 kHz (예: `17650`) |
| `--mode` | `am`(방송 기본), `usb`, `lsb`, `cw` … |
| `--seconds` | 한 조각 길이 (기본 30초) |
| `--loop` | 녹음→번역 반복 |
| `--lang` | 원어 강제 (`zh`, `ja`, `ru` …), 기본 자동 |
| `--whisper-model` | 기본 `mlx-community/whisper-large-v3-turbo` |
| `--llm` | 기본 `gemma4:e4b` (Ollama) |
| `--save` | 결과 JSONL 저장 |

## 구현 메모

### KiwiSDR

`kiwirecorder.py` 를 `--tlimit` 없이 계속 실행해 WAV 를 증분 append 하고, 파일 끝을
tail 하면서 오디오를 얻습니다. 신호 세기는 stdout 의 `RSSI: -xx.x` 를 사용합니다.
(오디오 dBFS 는 AGC 때문에 항상 비슷하게 정규화되어 신호 판단에 쓸 수 없습니다.)

### WebSDR

`playwright` 로 Chrome 을 headless 실행하고, 페이지의 `AudioContext` 에
`createScriptProcessor` 노드를 삽입해 PCM 을 `ws://127.0.0.1:8765/ws/audio` 로 보냅니다.
로컬 페이지 → `127.0.0.1` WebSocket 전송이 차단되는 문제는 다음 플래그로 해결합니다.

```
--disable-features=LocalNetworkAccessChecks
```

### 실시간 처리

수신/재생 스레드와 인식·번역 스레드를 분리했습니다. 원음은 끊기지 않게 바로 재생하고,
자막은 고정 길이(기본 25초) 청크 단위로 조금 늦게 표시됩니다.

## 한계와 팁

- **단파는 원래 잡음이 많습니다.** 페이딩·혼신·음악이 섞이면 Whisper 가 일부를 놓치거나
  비슷한 발음으로 잘못 적을 수 있습니다. 번역 프롬프트가 이를 감안하지만 100% 정확하진 않습니다.
- **뉴스/토크가 음악보다 잘 됩니다.** 노래 가사는 인식률이 떨어집니다.
- **주파수는 시간대마다 바뀝니다.** 방송 스케줄과 실제 수신 상태를 함께 보세요.
- **실시간성**: 25초 조각이면 대략 30~40초 지연입니다. `--seconds`/청크를 줄이면 빨라지지만
  인식 품질이 떨어집니다.
- **언어 감지**: 30초 이상 넣어야 안정적입니다. 짧으면 `--lang` 으로 고정하세요.
- 일부 수신기는 혼잡하거나 접속이 거부될 수 있습니다. 다른 수신기를 골라 보세요.

## 공개 수신기 예절 (중요)

- receiverbook.de 는 **수신기 목록 디렉터리**일 뿐, 오디오를 제공하지 않습니다. 각 수신기 운영자의 규칙을 따르세요.
- "Ask before tuning" 같은 안내가 있는 수신기는 먼저 허락을 구하세요.
- 동시 접속 수가 제한된 서버가 많습니다. **한 번에 한 연결**만 쓰고, 짧은 간격으로 연속 재접속하지 마세요.
- 상업적/대량 자동 수신은 운영자에게 문의하세요.

## 파일 구성

```
server.py         FastAPI + WebSocket 대시보드 서버
engine.py         수신·원음 분배·전사/번역·스캔 엔진
swtranslate.py    CLI 파이프라인 (녹음 → 전사 → 번역)
scan.py           CLI 주파수 스캔 (RSSI)
static/           대시보드 프런트엔드 (HTML/CSS/JS)
kiwiclient/       KiwiSDR 공식 파이썬 클라이언트
rec/              녹음/스캔 임시 파일 (git 제외)
```

## 참고

- KiwiSDR 원격 제어/녹음: <https://github.com/jks-prv/kiwiclient>
- 수신기 목록: <https://www.receiverbook.de>
- Whisper: <https://github.com/openai/whisper> / mlx-whisper
- Ollama: <https://ollama.com>
