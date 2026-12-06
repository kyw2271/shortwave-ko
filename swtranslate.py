#!/usr/bin/env python3
"""
단파 라디오 → 한국어 번역 파이프라인
Shortwave radio -> Korean translation pipeline.

  1) receiverbook.de 에 등록된 KiwiSDR 중 하나에 접속해 원하는 주파수를 녹음
  2) Whisper(mlx)로 음성을 텍스트로 전사 (언어 자동 감지)
  3) 로컬 Ollama LLM으로 한국어 번역

사용 예:
  .venv/bin/python swtranslate.py --preset germany --freq 6070
  .venv/bin/python swtranslate.py --server kiwisdr-dk0ffo.hamspirit.de --freq 17550 --seconds 40
  .venv/bin/python swtranslate.py --preset germany --freq 6070 --loop
  .venv/bin/python swtranslate.py --wav rec/myclip.wav        # 이미 받은 파일만 처리
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import wave

import numpy as np
from scipy.signal import butter, resample_poly, sosfilt

HERE = os.path.dirname(os.path.abspath(__file__))
KIWI = os.path.join(HERE, "kiwiclient", "kiwirecorder.py")
REC_DIR = os.path.join(HERE, "rec")

# 라이브러리 진행 표시줄/경고 소음 줄이기
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

DEFAULT_WHISPER = "mlx-community/whisper-large-v3-turbo"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
DEFAULT_LLM = os.environ.get("SW_LLM", "gemma4:e4b")

# receiverbook.de 에 올라와 있는 KiwiSDR 예시 (서버는 수시로 바뀝니다)
PRESETS = {
    "germany":     ("kiwisdr-dk0ffo.hamspirit.de", 8073),
    "berlin":      ("thomas0177.ddns.net", 8074),
    "switzerland": ("hb9re.ddns.net", 8081),
    "finland":     ("oh5liz.proxy.kiwisdr.com", 8073),
    "austria":     ("witikiwi.ddns.net", 8073),
    "newzealand":  ("kiwisdr2.owdjim.gen.nz", 8075),
    "usa":         ("sigmasdr.ddns.net", 8075),
}

LANG_NAMES = {
    "ko": "Korean", "en": "English", "ja": "Japanese", "zh": "Chinese",
    "ru": "Russian", "fr": "French", "de": "German", "es": "Spanish",
    "pt": "Portuguese", "it": "Italian", "ar": "Arabic", "fa": "Persian",
    "tr": "Turkish", "hi": "Hindi", "id": "Indonesian", "vi": "Vietnamese",
    "th": "Thai", "nl": "Dutch", "pl": "Polish", "uk": "Ukrainian",
    "ro": "Romanian", "sv": "Swedish", "cs": "Czech", "el": "Greek",
}


def log(msg=""):
    print(msg, flush=True)


def record(host, port, freq, mode, seconds, tag="clip"):
    """kiwirecorder.py 로 seconds 초 동안 녹음하고 (wav 경로, RSSI dBm) 반환."""
    os.makedirs(REC_DIR, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", tag)
    name = f"{safe}_{int(time.time())}_{int(float(freq))}"
    out = os.path.join(REC_DIR, name + ".wav")
    cmd = [
        sys.executable, KIWI,
        "-s", host, "-p", str(port),
        "-f", str(freq), "-m", mode,
        "--tlimit", str(seconds),
        "--fn", name, "-d", REC_DIR,
        "--connect-retries", "1", "--busy-retries", "1",
        "--connect-timeout", "12", "--busy-timeout", "3",
    ]
    try:
        p = subprocess.run(cmd, timeout=seconds + 90, capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        raise RuntimeError("녹음 시간 초과 (서버가 응답하지 않음)")
    if not os.path.exists(out) or os.path.getsize(out) < 2000:
        detail = (p.stdout or "")[-400:] + (p.stderr or "")[-400:]
        raise RuntimeError(
            "녹음 실패 — 서버가 혼잡하거나 접속이 막혔을 수 있습니다. "
            "다른 --preset/--server 를 시도하세요.\n" + detail.strip()
        )
    vals = [float(x) for x in re.findall(r"RSSI:\s*(-?\d+(?:\.\d+)?)", p.stdout or "")]
    rssi = float(np.median(vals)) if vals else None
    return out, rssi


def wav_to_float(path, target_sr=16000):
    with wave.open(path, "rb") as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw == 2:
        a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 4:
        a = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sw == 1:
        a = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise RuntimeError("지원하지 않는 샘플 폭: %d byte" % sw)
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    if sr != target_sr:
        a = resample_poly(a, target_sr, sr).astype(np.float32)
    return a


def condition(a, sr=16000):
    """단파 특유의 럼블/저역 잡음을 살짝 정리."""
    if len(a) == 0:
        return a
    a = a - float(np.mean(a))
    sos = butter(4, 120, btype="highpass", fs=sr, output="sos")
    a = sosfilt(sos, a).astype(np.float32)
    peak = float(np.max(np.abs(a))) or 1.0
    if peak < 0.5:  # 너무 작으면 정규화 (클리핑 방지 위해 -4 dB)
        a = a / peak * 0.63
    return a.astype(np.float32)


def transcribe(audio, model, language="auto"):
    import contextlib
    import io
    import mlx_whisper
    kw = dict(
        path_or_hf_repo=model,
        condition_on_previous_text=False,
        temperature=0.0,
        no_speech_threshold=0.6,
        compression_ratio_threshold=2.4,
        verbose=False,
    )
    if language and language != "auto":
        kw["language"] = language
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            r = mlx_whisper.transcribe(audio, **kw)
    except Exception as e:
        raise RuntimeError("Whisper 전사 실패: %s\n%s" % (e, buf.getvalue()[-800:]))
    text = " ".join(s.get("text", "").strip() for s in r.get("segments", []))
    text = text.strip() or (r.get("text") or "").strip()
    return text, r.get("language", language)


def translate(text, src_lang, model):
    if not text.strip():
        return ""
    langname = LANG_NAMES.get(src_lang, src_lang or "unknown")
    prompt = (
        "You are a professional broadcast subtitle translator. The text below is an "
        "automatic speech-recognition transcript of a shortwave radio broadcast in "
        f"{langname}. It may contain noise, music cues, partial words and mis-hearings. "
        "Translate it into natural, fluent Korean (한국어). Keep proper nouns, place names "
        "and numbers accurate. Do not add commentary. If a fragment is unintelligible, "
        "omit it instead of inventing content. Output only the Korean translation.\n\n"
        "TRANSCRIPT:\n" + text
    )
    body = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0.2, "num_predict": 1500, "num_ctx": 8192},
    }).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA_URL + "/api/generate", data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.load(r).get("response", "").strip()
    except Exception as e:
        raise RuntimeError(
            "Ollama 번역 실패 (%s). `ollama serve` 및 `ollama pull %s` 상태를 확인하세요." % (e, model)
        )


def process(path, args, stamp=None):
    audio = condition(wav_to_float(path))
    dur = len(audio) / 16000.0
    log("─" * 60)
    if stamp:
        log("🕒 %s  (%.0f초 분량)" % (stamp, dur))
    text, lang = transcribe(audio, args.whisper_model, args.lang)
    if not text:
        log("(음성 인식 결과 없음 — 음악이거나 신호가 약함)")
        return {"time": stamp, "audio": path, "seconds": round(dur, 1),
                "language": lang, "text": "", "korean": ""}
    log("🌐 감지 언어: %s" % lang)
    log("📝 원문: %s" % text)
    korean = translate(text, lang, args.llm)
    log("🇰🇷 한국어: %s" % korean)
    rec = {"time": stamp, "audio": path, "seconds": round(dur, 1),
           "language": lang, "text": text, "korean": korean}
    if args.save:
        with open(args.save, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def main():
    ap = argparse.ArgumentParser(
        description="receiverbook.de / KiwiSDR 단파 방송을 받아 한국어로 번역합니다.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--preset", choices=sorted(PRESETS), help="미리 지정된 수신기")
    ap.add_argument("--server", help="KiwiSDR 호스트 (예: kiwisdr-dk0ffo.hamspirit.de)")
    ap.add_argument("--port", type=int, default=8073, help="KiwiSDR 포트 (기본 8073)")
    ap.add_argument("--freq", type=float, help="주파수 kHz (예: 6070)")
    ap.add_argument("--mode", default="am", help="복조 방식: am, usb, lsb, cw ... (기본 am)")
    ap.add_argument("--seconds", type=int, default=30, help="한 조각 녹음 길이(초), 기본 30")
    ap.add_argument("--lang", default="auto", help="원어 강제 지정(ko/en/ja/zh/...), 기본 auto")
    ap.add_argument("--wav", help="녹음하지 않고 기존 wav 파일만 처리")
    ap.add_argument("--loop", action="store_true", help="계속 녹음→번역 반복 (실시간에 가깝게)")
    ap.add_argument("--save", help="결과를 JSONL 로 저장할 경로")
    ap.add_argument("--whisper-model", default=DEFAULT_WHISPER, help="mlx-whisper 모델")
    ap.add_argument("--llm", default=DEFAULT_LLM, help="Ollama 번역 모델")
    ap.add_argument("--list-presets", action="store_true", help="프리셋 수신기 목록 출력")
    args = ap.parse_args()

    if args.list_presets:
        for k, (h, p) in PRESETS.items():
            log("%-12s %s:%d" % (k, h, p))
        return

    if args.wav:
        process(args.wav, args)
        return

    if args.preset:
        host, port = PRESETS[args.preset]
        if args.port == 8073:
            args.port = port
    elif args.server:
        host = args.server
    else:
        ap.error("--preset 또는 --server 중 하나가 필요합니다 (--wav 도 가능)")

    if not args.freq:
        ap.error("--freq (kHz) 가 필요합니다")

    log("📻 수신기 %s:%d  ·  %.1f kHz  ·  %s" % (host, args.port, args.freq, args.mode.upper()))
    if args.seconds < 10:
        log("⚠️  Whisper 인식 품질을 위해 15초 이상을 권장합니다.")

    try:
        if args.loop:
            log("🔁 Ctrl-C 로 멈출 때까지 계속합니다.\n")
            while True:
                try:
                    wav, rssi = record(host, args.port, args.freq, args.mode, args.seconds, tag="loop")
                    if rssi is not None:
                        log("📶 신호 세기: %.1f dBm" % rssi)
                    process(wav, args, stamp=time.strftime("%Y-%m-%d %H:%M:%S"))
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    log("❗ %s" % e)
                    time.sleep(5)
        else:
            wav, rssi = record(host, args.port, args.freq, args.mode, args.seconds, tag="one")
            log("💾 녹음: %s" % wav)
            if rssi is not None:
                log("📶 신호 세기: %.1f dBm" % rssi)
                if rssi < -95:
                    log("⚠️  신호가 약합니다. 딜레이/페이딩이 심하면 다른 주파수나 시간대를 시도하세요.")
            process(wav, args, stamp=time.strftime("%Y-%m-%d %H:%M:%S"))
    except KeyboardInterrupt:
        log("\n중단했습니다.")


if __name__ == "__main__":
    main()
