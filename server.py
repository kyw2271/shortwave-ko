#!/usr/bin/env python3
"""
실시간 단파 번역 대시보드 서버.
  .venv/bin/python server.py            # http://127.0.0.1:8765
  .venv/bin/python server.py --open
"""
import argparse
import asyncio
import json
import os
import webbrowser
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnected

from engine import Engine

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
REC_DIR = os.path.join(HERE, "rec")
os.makedirs(REC_DIR, exist_ok=True)

engine = Engine()
ui_clients = set()
listen_qs = set()          # 원음 재생 클라이언트별 asyncio.Queue
SERVER_PORT = 8765


async def broadcast_loop():
    while True:
        msg = await engine.aq.get()
        text = json.dumps(msg, ensure_ascii=False)
        dead = []
        for ws in list(ui_clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            ui_clients.discard(ws)


async def audio_loop():
    """엔진이 보낸 PCM(int16)을 원음 청취 클라이언트에 팬아웃."""
    while True:
        rate, data = await engine.audio_q.get()
        for q in list(listen_qs):
            try:
                q.put_nowait((rate, data))
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                except Exception:
                    pass
                try:
                    q.put_nowait((rate, data))
                except Exception:
                    pass


@asynccontextmanager
async def lifespan(app):
    loop = asyncio.get_running_loop()
    engine.bind_loop(loop, asyncio.Queue(), asyncio.Queue(maxsize=40))
    tasks = [asyncio.create_task(broadcast_loop()), asyncio.create_task(audio_loop())]
    yield
    for t in tasks:
        t.cancel()
    engine.stop()
    engine.stop_scan()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


@app.get("/audio/{name}")
async def audio(name: str):
    safe = os.path.basename(name)
    path = os.path.join(REC_DIR, safe)
    if not os.path.isfile(path):
        return {"error": "not found"}
    return FileResponse(path, media_type="audio/wav")


@app.websocket("/ws")
async def ws_ui(ws: WebSocket):
    await ws.accept()
    ui_clients.add(ws)
    await ws.send_json(engine.snapshot())
    try:
        while True:
            raw = await ws.receive_text()
            try:
                cmd = json.loads(raw)
            except Exception:
                continue
            action = cmd.get("action")
            if action == "start":
                cfg = cmd.get("config", {})
                cfg["audio_ws"] = "ws://127.0.0.1:%d/ws/audio" % SERVER_PORT
                ok = await asyncio.to_thread(engine.start, cfg)
                if not ok:
                    await ws.send_json({"type": "error",
                                        "message": "이전 수신을 정리하는 중입니다. 잠시 후 다시 시도하세요."})
            elif action == "stop":
                engine.stop()
            elif action == "scan":
                engine.start_scan(cmd.get("config", {}))
            elif action == "stop_scan":
                engine.stop_scan()
            elif action == "ping":
                await ws.send_json({"type": "pong"})
    except (WebSocketDisconnect, WebSocketDisconnected):
        pass
    finally:
        ui_clients.discard(ws)


@app.websocket("/ws/audio")
async def ws_audio(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes"):
                engine.push_audio(msg["bytes"])
            elif msg.get("text"):
                try:
                    info = json.loads(msg["text"])
                    if info.get("type") == "hello":
                        engine.set_audio_rate(info.get("rate", 48000))
                except Exception:
                    pass
    except (WebSocketDisconnect, WebSocketDisconnected):
        pass


@app.websocket("/ws/listen")
async def ws_listen(ws: WebSocket):
    """UI 원음 재생: PCM int16 프레임 + 샘플레이트 헤더."""
    await ws.accept()
    q = asyncio.Queue(maxsize=12)
    listen_qs.add(q)
    engine.listeners = len(listen_qs)
    last_rate = None
    try:
        while True:
            rate, data = await q.get()
            if rate != last_rate:
                await ws.send_text(json.dumps({"type": "rate", "rate": rate}))
                last_rate = rate
            await ws.send_bytes(data)
    except (WebSocketDisconnect, WebSocketDisconnected, RuntimeError):
        pass
    finally:
        listen_qs.discard(q)
        engine.listeners = len(listen_qs)


def main():
    global SERVER_PORT
    ap = argparse.ArgumentParser(description="실시간 단파 번역 대시보드")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="브라우저 자동 열기")
    args = ap.parse_args()
    SERVER_PORT = args.port
    url = "http://%s:%d" % (args.host, args.port)
    print("🎧 실시간 단파 번역 대시보드  →  %s" % url, flush=True)
    if args.open:
        webbrowser.open(url)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
