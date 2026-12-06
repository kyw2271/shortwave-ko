#!/usr/bin/env python3
"""
주파수 스캔 도우미 — 여러 단파 방송 주파수를 짧게 녹음해 신호 세기(dBFS)를 비교합니다.
서버가 동시 접속을 제한하는 경우가 많아 기본은 순차(1개씩) 실행입니다.

사용 예:
  .venv/bin/python scan.py --preset germany --freqs 6005,6070,7200,9580,9750,11780,13650,15110,17550
  .venv/bin/python scan.py --server kiwisdr-dk0ffo.hamspirit.de --band 49m
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
KIWI = os.path.join(HERE, "kiwiclient", "kiwirecorder.py")
OUT = os.path.join(HERE, "rec", "scan")
sys.path.insert(0, HERE)
from swtranslate import PRESETS  # noqa: E402

BANDS = {
    "120m": (2300, 2495), "90m": (3200, 3400), "75m": (3900, 4000),
    "60m": (4750, 5060), "49m": (5900, 6200), "41m": (7200, 7450),
    "31m": (9400, 9900), "25m": (11600, 12100), "22m": (13570, 13870),
    "19m": (15100, 15800), "16m": (17480, 17900), "15m": (18900, 19020),
    "13m": (21450, 21850), "11m": (25670, 26100),
}
# 흔히 방송이 올라오는 대표 주파수
COMMON = [6005, 6070, 6155, 7200, 7265, 7440, 9410, 9580, 9610, 9635, 9650,
          9735, 9750, 9840, 9860, 9900, 9955, 11640, 11780, 11800, 11910,
          12035, 13650, 13710, 15110, 15250, 15495, 15530, 15610, 17550, 17810]


def band_freqs(name, step=5):
    lo, hi = BANDS[name]
    return list(range(lo, hi + 1, step))


def one(host, port, freq, secs):
    os.makedirs(OUT, exist_ok=True)
    name = "scan_%d" % int(freq)
    for old in glob.glob(os.path.join(OUT, name + "*.wav")):
        os.remove(old)
    cmd = [sys.executable, KIWI, "-s", host, "-p", str(port),
           "-f", str(freq), "-m", "am", "--tlimit", str(secs),
           "--fn", name, "-d", OUT,
           "--connect-retries", "1", "--busy-retries", "1",
           "--connect-timeout", "8", "--busy-timeout", "3"]
    try:
        p = subprocess.run(cmd, timeout=secs + 40, capture_output=True, text=True)
    except Exception:
        return None
    vals = [float(x) for x in re.findall(r"RSSI:\s*(-?\d+(?:\.\d+)?)", p.stdout or "")]
    if vals:
        return float(np.median(vals))
    # RSSI 를 못 읽으면 오디오 RMS 로 대체
    wavs = glob.glob(os.path.join(OUT, name + "*.wav"))
    if not wavs:
        return None
    try:
        with wave.open(max(wavs, key=os.path.getmtime), "rb") as w:
            d = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    except Exception:
        return None
    if len(d) == 0:
        return None
    rms = float(np.sqrt(np.mean(d ** 2)))
    return 20 * np.log10((rms + 1e-9) / 32768) - 80  # 대략적 보정


def main():
    ap = argparse.ArgumentParser(description="단파 방송 주파수 신호 세기 스캔")
    ap.add_argument("--preset", choices=sorted(PRESETS))
    ap.add_argument("--server")
    ap.add_argument("--port", type=int, default=8073)
    ap.add_argument("--freqs", help="쉼표로 구분한 주파수(kHz). 없으면 대표 주파수 사용")
    ap.add_argument("--band", choices=sorted(BANDS), help="밴드 전체를 5 kHz 간격으로 스캔")
    ap.add_argument("--seconds", type=int, default=4, help="주파수당 녹음 길이(초)")
    args = ap.parse_args()

    if args.preset:
        host, port = PRESETS[args.preset]
    elif args.server:
        host, port = args.server, args.port
    else:
        ap.error("--preset 또는 --server 필요")

    if args.band:
        freqs = band_freqs(args.band)
    elif args.freqs:
        freqs = [float(x) for x in args.freqs.split(",") if x.strip()]
    else:
        freqs = COMMON

    print("📻 %s:%d  ·  %d개 주파수 스캔\n" % (host, port, len(freqs)))
    rows = []
    for i, f in enumerate(freqs, 1):
        db = one(host, port, f, args.seconds)
        label = "%.1f dBm" % db if db is not None else "접속실패/무응답"
        print("[%2d/%2d] %8.0f kHz  %s" % (i, len(freqs), f, label), flush=True)
        if db is not None:
            rows.append((f, db))

    print("\n=== 신호가 강한 순서 ===")
    for f, db in sorted(rows, key=lambda x: -x[1])[:12]:
        bar = "█" * max(0, min(40, int((db + 110) / 1.5)))
        print("%8.0f kHz  %6.1f dBm  %s" % (f, db, bar))
    print("\n※ dBm 이 -80 이상이면 강한 신호, -100 근처면 잡음 수준입니다.")
    print("   가장 센 주파수로 swtranslate.py 를 실행해 보세요.")


if __name__ == "__main__":
    main()
