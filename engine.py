"""
실시간 수신 엔진 — KiwiSDR(연속 녹음) 또는 WebSDR(브라우저 오디오 탭).

구조:
  수신 스레드 ──┬─▶ audio_q  ──▶ UI 원음 재생 (/ws/listen)
                └─▶ proc_q   ──▶ 인식·번역 스레드 ──▶ 자막 브로드캐스트

인식/번역이 오디오 수신을 막지 않으므로 원음은 끊기지 않고,
자막만 몇 초 늦게 따라옵니다.
"""
import asyncio
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import wave

import numpy as np
from scipy.signal import resample_poly

import swtranslate as sw

HERE = os.path.dirname(os.path.abspath(__file__))
REC_DIR = sw.REC_DIR

KIWI_PRESETS = {
    "germany": ("kiwisdr-dk0ffo.hamspirit.de", 8073),
    "berlin": ("thomas0177.ddns.net", 8074),
    "switzerland": ("hb9re.ddns.net", 8081),
    "finland": ("oh5liz.proxy.kiwisdr.com", 8073),
    "austria": ("witikiwi.ddns.net", 8073),
    "newzealand": ("kiwisdr2.owdjim.gen.nz", 8075),
    "usa": ("sigmasdr.ddns.net", 8075),
}

WEBSDR_PRESETS = {
    "utwente": ("websdr.ewi.utwente.nl", 8901),
    "utah": ("websdr1.sdrutah.org", 8901),
    "kfs": ("websdr1.kfsdr.com", 8901),
    "neworleans": ("kb5avy.hopto.org", 8903),
    "ravensburg": ("dk0te.dhbw-ravensburg.de", 8901),
}

# 방송 밴드 (kHz)
BANDS = {
    "49m": (5900, 6200),
    "41m": (7200, 7450),
    "31m": (9400, 9900),
    "25m": (11600, 12100),
    "22m": (13570, 13870),
    "19m": (15100, 15800),
    "16m": (17480, 17900),
    "13m": (21450, 21850),
}

# WebSDR 페이지 안에서 스피커로 가는 Web Audio 노드를 가로채 PCM 을 서버로 보낸다.
# (공식 웹 클라이언트가 복조한 오디오를 그대로 사용)
WEBSDR_INJECT = r"""
(() => {
  const WS_URL = "__WS_URL__";
  let ws = null, rate = 48000;
  function ensure() {
    if (ws && (ws.readyState === 0 || ws.readyState === 1)) return ws;
    try {
      ws = new WebSocket(WS_URL);
      ws.binaryType = 'arraybuffer';
      ws.onopen = () => { try { ws.send(JSON.stringify({type:'hello', rate: rate})); } catch(e){} };
    } catch (e) { ws = null; }
    return ws;
  }
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;
  const orig = AC.prototype.createScriptProcessor;
  AC.prototype.createScriptProcessor = function(...args) {
    const node = orig.apply(this, args);
    try {
      const ctx = this;
      rate = ctx.sampleRate || rate;
      const tap = orig.call(ctx, 4096, 1, 1);
      tap.onaudioprocess = (ev) => {
        const ch = ev.inputBuffer.getChannelData(0);
        const out = new Int16Array(ch.length);
        for (let i = 0; i < ch.length; i++) {
          let s = ch[i];
          if (s > 1) s = 1; else if (s < -1) s = -1;
          out[i] = (s * 32767) | 0;
        }
        const w = ensure();
        if (w && w.readyState === 1) {
          try { w.send(out.buffer); } catch (e) {}
        }
      };
      const att = ctx.createGain();
      att.gain.value = 0.9;
      node.connect(att);
      att.connect(tap);
      const zero = ctx.createGain();
      zero.gain.value = 0;
      tap.connect(zero);
      zero.connect(ctx.destination);
    } catch (e) { console.error('sw tap', e); }
    return node;
  };
})();
"""


def websdr_url(server, port, freq, mode):
    m = (mode or "am").lower()
    if m not in ("am", "usb", "lsb", "cw", "fm"):
        m = "am"
    return "http://%s:%d/?tune=%d%s" % (server, int(port), int(float(freq)), m)


def parse_wav_header(path):
    """성장 중인 WAV 파일의 (rate, ch, bits, data_offset) 을 읽는다."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(512)
    except OSError:
        return None
    if len(hdr) < 44 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
        return None
    pos, rate, ch, bits, off = 12, 12000, 1, 16, None
    while pos + 8 <= len(hdr):
        cid = hdr[pos:pos + 4]
        size = int.from_bytes(hdr[pos + 4:pos + 8], "little")
        if cid == b"fmt " and pos + 24 <= len(hdr):
            ch = int.from_bytes(hdr[pos + 10:pos + 12], "little")
            rate = int.from_bytes(hdr[pos + 12:pos + 16], "little")
            bits = int.from_bytes(hdr[pos + 22:pos + 24], "little")
        elif cid == b"data":
            off = pos + 8
            break
        pos += 8 + size + (size & 1)
    if off is None:
        return None
    return rate, max(1, ch), bits, off


def write_wav_16k(a, path):
    a = np.clip(a, -1.0, 1.0)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes((a * 32767).astype("<i2").tobytes())
    return path


class Engine:
    def __init__(self):
        self.msg_q = queue.Queue()      # (사용 안 함, 호환용)
        self.aq = None                  # UI 자막 브로드캐스트용 asyncio.Queue
        self.audio_q = None             # 원음 재생용 asyncio.Queue
        self.loop = None

        self.audio_in = queue.Queue()   # WebSDR 페이지 PCM -> 엔진 스레드
        self.proc_q = queue.Queue(maxsize=3)

        self.stop_event = threading.Event()
        self.scan_stop = threading.Event()
        self.thread = None
        self.proc_thread = None
        self.scan_thread = None
        self.scan_proc = None
        self.run_id = 0
        self.scanning = False

        self.running = False
        self.listeners = 0
        self.config = {}
        self.audio_rate = 48000
        self._kiwi_rssi = None
        self._last_level = 0.0
        self._last_audio = 0.0

    # ---------- UI plumbing ----------
    def bind_loop(self, loop, aq, audio_q):
        self.loop = loop
        self.aq = aq
        self.audio_q = audio_q

    def emit(self, msg):
        msg.setdefault("t", time.time())
        if self.loop and self.aq:
            self.loop.call_soon_threadsafe(self.aq.put_nowait, msg)

    def snapshot(self):
        return {
            "type": "state", "running": self.running, "config": self.config,
            "kiwi_presets": {k: {"server": v[0], "port": v[1]} for k, v in KIWI_PRESETS.items()},
            "websdr_presets": {k: {"server": v[0], "port": v[1]} for k, v in WEBSDR_PRESETS.items()},
        }

    # ---------- 제어 ----------
    def start(self, cfg):
        if self.thread and self.thread.is_alive():
            self.stop_event.set()
            self.thread.join(timeout=8)
        if self.thread and self.thread.is_alive():
            return False
        if self.scan_thread and self.scan_thread.is_alive():
            self.scan_stop.set()
            self.scan_thread.join(timeout=6)

        self._drain_audio()
        self._cleanup_old_files()
        self.scan_stop.set()
        self.run_id += 1
        self.stop_event.clear()
        self.config = dict(cfg)
        self.running = True
        self._kiwi_rssi = None

        self.proc_thread = threading.Thread(target=self._process_loop, args=(self.run_id,), daemon=True)
        self.proc_thread.start()
        self.thread = threading.Thread(target=self._run, args=(dict(cfg), self.run_id), daemon=True)
        self.thread.start()
        self.emit({"type": "state", "running": True, "config": self.config})
        return True

    def stop(self):
        self.stop_event.set()
        self.running = False
        self.emit({"type": "state", "running": False, "config": self.config})

    def _drain_audio(self):
        try:
            while True:
                self.audio_in.get_nowait()
        except queue.Empty:
            pass

    def _cleanup_old_files(self):
        cutoff = time.time() - 2 * 3600
        try:
            for name in os.listdir(REC_DIR):
                if not name.endswith(".wav"):
                    continue
                p = os.path.join(REC_DIR, name)
                try:
                    if os.path.getmtime(p) < cutoff:
                        os.remove(p)
                except OSError:
                    pass
        except OSError:
            pass

    # ---------- WebSDR 페이지 -> 엔진 ----------
    def push_audio(self, data):
        if not self.running or self.config.get("source") != "websdr":
            return
        self._last_audio = time.time()
        self.audio_in.put(data)

    def set_audio_rate(self, rate):
        try:
            self.audio_rate = int(rate) or 48000
        except Exception:
            self.audio_rate = 48000

    # ---------- 원음 재생 ----------
    def _play(self, rate, raw):
        """엔진 스레드 -> asyncio.Queue 로 PCM(int16) 전달."""
        if self.listeners <= 0 or not self.loop or not self.audio_q:
            return
        self.loop.call_soon_threadsafe(self._put_audio, int(rate), raw)

    def _put_audio(self, rate, raw):
        q = self.audio_q
        if q is None or self.listeners <= 0:
            return
        try:
            q.put_nowait((rate, raw))
        except asyncio.QueueFull:
            try:
                q.get_nowait()
            except Exception:
                pass
            try:
                q.put_nowait((rate, raw))
            except Exception:
                pass

    # ---------- 수신 스레드 ----------
    def _run(self, cfg, run_id):
        try:
            if cfg.get("source") == "websdr":
                self._run_websdr(cfg, run_id)
            else:
                self._run_kiwi(cfg, run_id)
        except Exception as e:
            self.emit({"type": "error", "message": str(e)})
        finally:
            try:
                self.proc_q.put_nowait(None)
            except queue.Full:
                try:
                    self.proc_q.get_nowait()
                    self.proc_q.put_nowait(None)
                except Exception:
                    pass
            if run_id == self.run_id:
                self.running = False
                self.emit({"type": "state", "running": False, "config": self.config})

    # ---------- KiwiSDR: 연속 녹음 + 파일 tail ----------
    def _run_kiwi(self, cfg, run_id):
        host, port = cfg["server"], int(cfg["port"])
        freq, mode = float(cfg["freq"]), cfg.get("mode", "am")
        secs = int(cfg.get("seconds", 25))

        self.emit({"type": "status", "text": "KiwiSDR 연결 중…"})
        name = "live_%d_%d" % (int(time.time()), int(freq))
        path = os.path.join(REC_DIR, name + ".wav")
        cmd = [
            sys.executable, sw.KIWI,
            "-s", host, "-p", str(port),
            "-f", str(freq), "-m", mode,
            "--fn", name, "-d", REC_DIR,
            "--connect-retries", "1", "--busy-retries", "1",
            "--connect-timeout", "12", "--busy-timeout", "3",
        ]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=False, bufsize=0)
        threading.Thread(target=self._read_kiwi_out, args=(p,), daemon=True).start()

        try:
            # WAV 헤더가 생길 때까지 대기
            hdr, t0 = None, time.time()
            while not self.stop_event.is_set() and time.time() - t0 < 25:
                if os.path.exists(path) and os.path.getsize(path) > 100:
                    hdr = parse_wav_header(path)
                    if hdr:
                        break
                if p.poll() is not None:
                    break
                time.sleep(0.2)
            if not hdr:
                raise RuntimeError(
                    "KiwiSDR 녹음 파일을 만들지 못했습니다 — 서버가 혼잡하거나 접속이 거부됐을 수 있습니다. "
                    "다른 수신기를 골라 보세요."
                )
            rate, ch, bits, pos = hdr
            self.emit({"type": "status", "text": "수신 중…"})

            need = int(secs * rate)
            chunk = np.zeros(0, dtype=np.int16)
            play_acc = np.zeros(0, dtype=np.int16)
            odd = b""

            while not self.stop_event.is_set() and run_id == self.run_id:
                size = os.path.getsize(path) if os.path.exists(path) else 0
                if size > pos:
                    with open(path, "rb") as f:
                        f.seek(pos)
                        raw = f.read(size - pos)
                    pos += len(raw)
                    if odd:
                        raw, odd = odd + raw, b""
                    if len(raw) % 2:
                        raw, odd = raw[:-1], raw[-1:]

                    a = np.frombuffer(raw, dtype="<i2")
                    if ch > 1 and len(a) >= ch:
                        a = a[:len(a) - (len(a) % ch)].reshape(-1, ch)[:, 0].copy()
                    else:
                        a = a.copy()

                    if len(a):
                        # 원음 재생 (약 0.15초씩 모아서 전송)
                        play_acc = np.concatenate([play_acc, a])
                        if len(play_acc) >= int(rate * 0.15):
                            self._play(rate, play_acc.tobytes())
                            play_acc = np.zeros(0, dtype=np.int16)
                        # 자막용 16k 청크
                        chunk = np.concatenate([chunk, a])
                        while len(chunk) >= need and not self.stop_event.is_set():
                            c, chunk = chunk[:need], chunk[need:]
                            self._queue_kiwi_chunk(c, rate, secs)
                else:
                    time.sleep(0.05)

                if time.time() - self._last_level > 1.0 and self._kiwi_rssi is not None:
                    self._last_level = time.time()
                    self.emit({"type": "level", "rssi": self._kiwi_rssi})

                if p.poll() is not None:
                    size = os.path.getsize(path) if os.path.exists(path) else 0
                    if size <= pos:
                        raise RuntimeError("KiwiSDR 연결이 종료되었습니다 (서버 혼잡 또는 시간 제한).")
        finally:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _read_kiwi_out(self, p):
        fd = p.stdout.fileno()
        buf = ""
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            buf = (buf + data.decode("utf-8", "replace"))[-600:]
            vals = re.findall(r"RSSI:\s*(-?\d+(?:\.\d+)?)", buf)
            if vals:
                try:
                    self._kiwi_rssi = float(vals[-1])
                except ValueError:
                    pass

    def _queue_kiwi_chunk(self, raw, rate, secs):
        a = raw.astype(np.float32) / 32768.0
        if rate != 16000:
            a = resample_poly(a, 16000, rate).astype(np.float32)
        a = sw.condition(a)
        path = write_wav_16k(a, os.path.join(
            REC_DIR, "chunk_%d_%d.wav" % (int(time.time() * 1000), int(self.config.get("freq", 0)))))
        self.emit({"type": "level", "rssi": self._kiwi_rssi})
        self._push_proc(a, path, self._kiwi_rssi)

    # ---------- WebSDR: 공식 페이지 오디오 탭 ----------
    def _run_websdr(self, cfg, run_id):
        from playwright.sync_api import sync_playwright

        host, port = cfg["server"], int(cfg["port"])
        url = websdr_url(host, port, cfg["freq"], cfg.get("mode", "am"))
        secs = int(cfg.get("seconds", 25))
        ws_url = cfg["audio_ws"]
        self.emit({"type": "status", "text": "WebSDR 페이지 여는 중…"})

        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="chrome", headless=True,
                args=[
                    "--autoplay-policy=no-user-gesture-required",
                    "--mute-audio",
                    "--disable-features=LocalNetworkAccessChecks",
                    "--disable-background-timer-throttling",
                    "--disable-renderer-backgrounding",
                    "--disable-backgrounding-occluded-windows",
                ],
            )
            try:
                ctx = browser.new_context()
                ctx.add_init_script(WEBSDR_INJECT.replace("__WS_URL__", ws_url))
                page = ctx.new_page()
                page.goto(url, wait_until="load", timeout=25000)

                ok = False
                for _ in range(40):
                    if self.stop_event.is_set():
                        return
                    try:
                        if page.evaluate("typeof window.soundapplet === 'object' && !!window.soundapplet"):
                            ok = True
                            break
                    except Exception:
                        pass
                    time.sleep(0.5)
                if not ok:
                    raise RuntimeError("WebSDR 페이지에서 오디오 모듈을 찾지 못했습니다. 다른 WebSDR 을 시도하세요.")

                try:
                    page.evaluate("window.soundapplet.audioresume && window.soundapplet.audioresume()")
                except Exception:
                    pass
                self.emit({"type": "status", "text": "WebSDR 수신 중…"})

                buf = np.zeros(0, dtype=np.float32)
                self._last_audio = time.time()
                while not self.stop_event.is_set() and run_id == self.run_id:
                    try:
                        data = self.audio_in.get(timeout=1.0)
                    except queue.Empty:
                        if time.time() - self._last_audio > 20:
                            raise RuntimeError("WebSDR 오디오가 20초째 들어오지 않습니다. 잠시 후 다시 시도하세요.")
                        continue
                    rate = self.audio_rate or 48000
                    a = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
                    self._play(rate, data)          # 원음 그대로 재생
                    buf = np.concatenate([buf, a])
                    need = int(secs * rate)
                    if len(buf) > need * 3:        # 처리 지연으로 밀린 오디오는 버림
                        buf = buf[-need:]
                    while len(buf) >= need and not self.stop_event.is_set():
                        c, buf = buf[:need], buf[need:]
                        self._queue_websdr_chunk(c, rate)
            finally:
                try:
                    browser.close()
                except Exception:
                    pass

    def _queue_websdr_chunk(self, chunk, rate):
        a16 = resample_poly(chunk, 16000, rate).astype(np.float32) if rate != 16000 else chunk
        a16 = np.clip(a16, -1.0, 1.0)
        level = 20 * np.log10(max(1e-6, float(np.sqrt(np.mean(a16 ** 2)))))
        self.emit({"type": "level", "dbfs": float(level)})
        path = write_wav_16k(a16, os.path.join(
            REC_DIR, "web_%d_%d.wav" % (int(time.time() * 1000), int(self.config.get("freq", 0)))))
        self._push_proc(sw.condition(a16), path, None)

    # ---------- 주파수 스캔 ----------
    def scan_freqs(self, cfg):
        if cfg.get("freqs"):
            return sorted({float(f) for f in cfg["freqs"] if 100 <= float(f) <= 30000})
        lo, hi = BANDS.get(cfg.get("band", "31m"), BANDS["31m"])
        step = float(cfg.get("step", 5) or 5)
        out, f = [], float(lo)
        while f <= hi + 1e-6:
            out.append(f)
            f += step
        return out

    def start_scan(self, cfg):
        if self.running:
            self.emit({"type": "error", "message": "수신 중에는 스캔할 수 없습니다. 먼저 수신을 중지하세요."})
            return False
        if self.scan_thread and self.scan_thread.is_alive():
            return False
        freqs = self.scan_freqs(cfg)
        if not freqs:
            self.emit({"type": "error", "message": "스캔할 주파수 범위가 비어 있습니다."})
            return False
        self.scan_stop.clear()
        self.scanning = True
        self.emit({"type": "scan", "event": "start", "total": len(freqs),
                   "source": cfg.get("source", "kiwi"), "band": cfg.get("band", "")})
        self.scan_thread = threading.Thread(target=self._scan_run, args=(dict(cfg), freqs), daemon=True)
        self.scan_thread.start()
        return True

    def stop_scan(self):
        self.scan_stop.set()
        p = self.scan_proc
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass

    def _scan_score(self, value, unit):
        if unit == "dbm":
            return max(0.0, min(100.0, (value + 112.0) / 48.0 * 100.0))
        return max(0.0, min(100.0, (value - 2800.0) / 40.0))

    def _scan_point(self, freq, value, unit):
        self.emit({"type": "scan", "event": "point", "freq": freq,
                   "value": round(float(value), 1), "unit": unit,
                   "score": round(self._scan_score(value, unit), 1)})

    def _scan_run(self, cfg, freqs):
        try:
            if cfg.get("source") == "websdr":
                results = self._scan_websdr(cfg, freqs)
            else:
                results = self._scan_kiwi(cfg, freqs)
            results.sort(key=lambda r: r["score"], reverse=True)
            self.emit({"type": "scan", "event": "done", "results": results})
        except Exception as e:
            self.emit({"type": "error", "message": "스캔 실패: %s" % e})
        finally:
            self.scanning = False
            self.emit({"type": "scan", "event": "end"})

    def _scan_kiwi(self, cfg, freqs):
        host, port = cfg["server"], int(cfg["port"])
        dwell = float(cfg.get("dwell", 1.0) or 1.0)
        wait = 0.2
        name = "scan_%d" % int(time.time())
        yaml_path = os.path.join(REC_DIR, name + ".yaml")
        with open(yaml_path, "w") as f:
            f.write("Scan:\n  frequencies: [%s]\n  wait: %s\n  dwell: %s\n"
                    % (", ".join("%g" % x for x in freqs), wait, dwell))
        cmd = [
            sys.executable, sw.KIWI,
            "-s", host, "-p", str(port), "-m", "am",
            "--fn", name, "-d", REC_DIR, "--test-mode",
            "--scan-yaml", yaml_path,
            "--connect-retries", "1", "--busy-retries", "1",
            "--connect-timeout", "12", "--busy-timeout", "3",
        ]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
        self.scan_proc = p
        pat = re.compile(r"RSSI:\s*(-?\d+(?:\.\d+)?)|Scan:.*?([0-9]+(?:\.[0-9]+)?)\s+kHz")
        samples = {f: [] for f in freqs}
        current = freqs[0]
        seen = set()
        results = []
        textbuf = ""
        finished = False
        deadline = time.time() + len(freqs) * (dwell + wait) + 30
        try:
            while not self.scan_stop.is_set() and time.time() < deadline:
                try:
                    chunk = p.stdout.read(4096)
                except Exception:
                    chunk = b""
                if not chunk:
                    if p.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                textbuf += chunk.decode("utf-8", "replace")
                tokens = re.split(r"[\r\n]", textbuf)
                textbuf = tokens.pop()          # 아직 끝나지 않은 줄은 다음 번에
                for tok in tokens:
                    for m in pat.finditer(tok):
                        if m.group(1) is not None:
                            try:
                                samples[current].append(float(m.group(1)))
                            except ValueError:
                                pass
                        else:
                            try:
                                nf = float(m.group(2))
                            except ValueError:
                                continue
                            if nf == current:
                                continue
                            if current in seen:      # 한 바퀴 다 돌았음
                                finished = True
                                break
                            vals = samples.get(current) or []
                            if vals:
                                med = float(np.median(vals))
                                results.append({"freq": current, "value": round(med, 1),
                                                "unit": "dbm",
                                                "score": round(self._scan_score(med, "dbm"), 1)})
                                self._scan_point(current, med, "dbm")
                            seen.add(current)
                            self.emit({"type": "scan", "event": "progress",
                                       "done": len(seen), "total": len(freqs)})
                            current = nf if nf in samples else freqs[min(len(seen), len(freqs) - 1)]
                    if finished:
                        break
                if finished:
                    break
            if not results and not any(samples.values()):
                detail = p.stdout.read(600).decode("utf-8", "replace") if p.poll() is not None else ""
                raise RuntimeError("KiwiSDR 가 스캔 응답을 주지 않았습니다. 서버가 혼잡할 수 있습니다. " + detail[-200:])
            # 마지막 주파수 마감
            vals = samples.get(current) or []
            if vals and current not in seen:
                med = float(np.median(vals))
                results.append({"freq": current, "value": round(med, 1),
                                "unit": "dbm", "score": round(self._scan_score(med, "dbm"), 1)})
                self._scan_point(current, med, "dbm")
            return results
        finally:
            try:
                p.terminate()
            except Exception:
                pass
            try:
                p.wait(timeout=3)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
            try:
                os.remove(yaml_path)
            except OSError:
                pass
            self.scan_proc = None

    def _scan_websdr(self, cfg, freqs):
        from playwright.sync_api import sync_playwright

        host, port = cfg["server"], int(cfg["port"])
        dwell = float(cfg.get("dwell", 1.0) or 1.0)
        url = "http://%s:%d/" % (host, port)
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="chrome", headless=True,
                args=["--autoplay-policy=no-user-gesture-required", "--mute-audio",
                      "--disable-features=LocalNetworkAccessChecks",
                      "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                      "--disable-backgrounding-occluded-windows"])
            try:
                page = browser.new_page()
                page.goto(url, wait_until="load", timeout=25000)
                ok = False
                for _ in range(40):
                    if self.scan_stop.is_set():
                        return results
                    try:
                        if page.evaluate("typeof window.soundapplet === 'object' && !!window.soundapplet"):
                            ok = True
                            break
                    except Exception:
                        pass
                    time.sleep(0.5)
                if not ok:
                    raise RuntimeError("WebSDR 페이지에서 오디오 모듈을 찾지 못했습니다.")
                time.sleep(2.5)   # 접속/오디오 초기화가 끝나기 전 튜닝하면 S-meter 가 갱신되지 않음
                page.evaluate("window.__sm = null; window.soundapplet.smetercallback = (v) => { window.__sm = v; };")
                # 오디오 파이프라인이 실제로 돌기 시작할 때까지 기다린다.
                # (페이지 로드 직후 audioresume 은 무시될 수 있음)
                page.evaluate("setfreq(%d)" % int(freqs[0]))
                for _ in range(24):
                    if self.scan_stop.is_set():
                        return results
                    try:
                        page.evaluate("window.soundapplet.audioresume && window.soundapplet.audioresume()")
                        v = page.evaluate("window.__sm")
                    except Exception:
                        v = None
                    if isinstance(v, (int, float)):
                        break
                    time.sleep(0.5)
                for i, f in enumerate(freqs):
                    if self.scan_stop.is_set():
                        break
                    page.evaluate("setfreq(%d)" % int(f))
                    time.sleep(0.35)
                    vals, end = [], time.time() + dwell
                    while time.time() < end:
                        try:
                            v = page.evaluate("window.__sm")
                        except Exception:
                            v = None
                        if isinstance(v, (int, float)):
                            vals.append(float(v))
                        time.sleep(0.12)
                    if vals:
                        med = float(np.median(vals))
                        results.append({"freq": f, "value": round(med, 1), "unit": "s",
                                        "score": round(self._scan_score(med, "s"), 1)})
                        self._scan_point(f, med, "s")
                    self.emit({"type": "scan", "event": "progress", "done": i + 1, "total": len(freqs)})
                return results
            finally:
                try:
                    browser.close()
                except Exception:
                    pass

    # ---------- 자막 처리 스레드 ----------
    def _push_proc(self, audio, path, rssi):
        item = (self.run_id, audio, path, rssi)
        try:
            self.proc_q.put_nowait(item)
        except queue.Full:
            try:
                self.proc_q.get_nowait()
            except Exception:
                pass
            try:
                self.proc_q.put_nowait(item)
            except Exception:
                pass

    def _process_loop(self, run_id):
        while True:
            item = self.proc_q.get()
            if item is None:
                break
            if item[0] != run_id:
                continue
            _, audio, path, rssi = item
            if len(audio) == 0:
                continue
            cfg = self.config
            self.emit({"type": "status", "text": "음성 인식 중…"})
            try:
                text, lang = sw.transcribe(
                    audio, cfg.get("whisper_model", sw.DEFAULT_WHISPER), cfg.get("lang", "auto"))
            except Exception as e:
                self.emit({"type": "error", "message": str(e)})
                continue
            korean = ""
            if text.strip():
                self.emit({"type": "status", "text": "한국어 번역 중…"})
                try:
                    korean = sw.translate(text, lang, cfg.get("llm", sw.DEFAULT_LLM))
                except Exception as e:
                    self.emit({"type": "error", "message": str(e)})
            self.emit({
                "type": "chunk",
                "time": time.strftime("%H:%M:%S"),
                "seconds": round(len(audio) / 16000.0, 1),
                "language": lang,
                "original": text,
                "korean": korean,
                "rssi": rssi,
                "audio": "/audio/" + os.path.basename(path),
            })
            if run_id == self.run_id:
                self.emit({"type": "status", "text": "수신 중…"})
