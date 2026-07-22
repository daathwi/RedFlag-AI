"""Digital Arrest Scam Shield — FastAPI backend.

Serves the SPA and exposes /ws/analyze, which opens one Gemini Live session
per browser connection. Call audio (PCM16 @ 16 kHz) streams into Live; input
transcription is pushed to the host chat in realtime; scam risk comes back via
the Live function call report_risk.

Text turns (demo / speech-capture) use send_client_content — send_realtime_input
with text was causing Live 1011 internal errors under this proxy pattern.
"""

import asyncio
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scam-shield")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-2.5-flash-native-audio-latest")

SYSTEM_INSTRUCTION = """\
You are a silent real-time fraud monitor on a phone call. Do NOT converse with callers.

After EVERY user utterance (audio or text), you MUST call report_risk with:
- risk_score: integer 0-100 (cumulative across the call; do not reset after calm segments)
- signals_detected: short labels for digital-arrest scam cues (fake CBI/police/ED/Customs/RBI, arrest threats, isolation, urgency, money/OTP/verification deposit, fake parcel/Aadhaar)
- explanation: one plain sentence for the victim
- recommendation: exactly one of: safe, caution, danger
- heard: what was just said
- verdict: exactly one of: safe, suspicious, fraud

Spoken audio reply: only the word "ok". Never warn the scammer.
"""

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="RedFlag AI")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", response_class=HTMLResponse)
async def landing() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "landing.html").read_text(encoding="utf-8"))


@app.head("/")
async def landing_head() -> Response:
    return Response(status_code=200)


@app.get("/app", response_class=HTMLResponse)
async def call_app() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


def _normalize_risk(data: dict):
    if not isinstance(data, dict):
        return None
    try:
        score = int(data.get("risk_score", 0))
    except (TypeError, ValueError):
        return None
    signals = data.get("signals_detected") or []
    if not isinstance(signals, list):
        signals = [str(signals)]

    rec = str(data.get("recommendation", "caution")).lower().strip()
    if rec not in ("safe", "caution", "danger"):
        if score > 60 or "danger" in rec or "fraud" in rec:
            rec = "danger"
        elif score > 30 or "caution" in rec or "suspect" in rec:
            rec = "caution"
        else:
            rec = "safe"

    verdict = str(data.get("verdict", rec)).lower().strip()
    if verdict not in ("safe", "suspicious", "fraud"):
        if rec == "danger" or score > 60:
            verdict = "fraud"
        elif rec == "caution" or score > 30:
            verdict = "suspicious"
        else:
            verdict = "safe"

    return {
        "risk_score": max(0, min(100, score)),
        "signals_detected": [str(s) for s in signals][:8],
        "explanation": str(data.get("explanation", ""))[:400],
        "recommendation": rec,
        "heard": str(data.get("heard", "") or ""),
        "verdict": verdict,
    }


def _is_mostly_silent(pcm16: bytes, threshold: int = 180) -> bool:
    if len(pcm16) < 4:
        return True
    total = 0
    count = 0
    for i in range(0, len(pcm16) - 1, 16):
        sample = int.from_bytes(pcm16[i : i + 2], "little", signed=True)
        total += sample * sample
        count += 1
    if count == 0:
        return True
    return (total / count) ** 0.5 < threshold


def _risk_tool():
    from google.genai import types

    return types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="report_risk",
                description="Report digital-arrest scam risk for the latest utterance on the call.",
                parameters={
                    "type": "OBJECT",
                    "properties": {
                        "risk_score": {
                            "type": "INTEGER",
                            "description": "Cumulative scam risk 0-100",
                        },
                        "signals_detected": {
                            "type": "ARRAY",
                            "items": {"type": "STRING"},
                        },
                        "explanation": {"type": "STRING"},
                        "recommendation": {
                            "type": "STRING",
                            "enum": ["safe", "caution", "danger"],
                        },
                        "heard": {"type": "STRING"},
                        "verdict": {
                            "type": "STRING",
                            "enum": ["safe", "suspicious", "fraud"],
                        },
                    },
                    "required": [
                        "risk_score",
                        "explanation",
                        "recommendation",
                        "heard",
                        "verdict",
                    ],
                },
            )
        ]
    )


@app.websocket("/ws/analyze")
async def ws_analyze(websocket: WebSocket) -> None:
    """Browser ↔ Gemini Live proxy (transcription + report_risk tool)."""
    await websocket.accept()

    if not GEMINI_API_KEY:
        await websocket.send_json(
            {"type": "error", "message": "GEMINI_API_KEY is not set on the server (.env)."}
        )
        await websocket.close()
        return

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    inbound: asyncio.Queue[tuple[str, bytes | str]] = asyncio.Queue(maxsize=32)
    stop = asyncio.Event()

    def _enqueue(kind: str, payload: bytes | str) -> None:
        if inbound.full():
            try:
                inbound.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            inbound.put_nowait((kind, payload))
        except asyncio.QueueFull:
            pass

    async def browser_reader() -> None:
        while not stop.is_set():
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            if message.get("bytes") is not None:
                chunk = message["bytes"]
                if not _is_mostly_silent(chunk):
                    _enqueue("audio", chunk)
            elif message.get("text"):
                try:
                    payload = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue
                if payload.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                elif payload.get("type") == "text" and payload.get("text"):
                    _enqueue("text", str(payload["text"]))

    async def run_live_session() -> None:
        attempt = 0
        while not stop.is_set():
            live_config = types.LiveConnectConfig(
                response_modalities=["AUDIO"],
                system_instruction=SYSTEM_INSTRUCTION,
                input_audio_transcription=types.AudioTranscriptionConfig(),
                thinking_config=types.ThinkingConfig(thinking_budget=0),
                tools=[_risk_tool()],
            )
            send_lock = asyncio.Lock()
            try:
                async with client.aio.live.connect(
                    model=GEMINI_LIVE_MODEL, config=live_config
                ) as session:
                    attempt = 0
                    await websocket.send_json(
                        {"type": "status", "message": "gemini-session-open"}
                    )

                    async def handle_tool_call(tool_call) -> None:
                        fcs = getattr(tool_call, "function_calls", None) or []
                        responses = []
                        for fc in fcs:
                            if fc.name == "report_risk":
                                risk = _normalize_risk(dict(fc.args or {}))
                                if risk is not None:
                                    heard = (risk.get("heard") or "").strip()
                                    if heard:
                                        await websocket.send_json(
                                            {
                                                "type": "transcript",
                                                "text": heard,
                                                "final": True,
                                            }
                                        )
                                    await websocket.send_json(
                                        {"type": "risk", "data": risk}
                                    )
                                else:
                                    log.warning("Bad report_risk args: %r", fc.args)
                            responses.append(
                                types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={"received": True},
                                )
                            )
                        if responses:
                            async with send_lock:
                                await session.send_tool_response(
                                    function_responses=responses
                                )

                    async def uplink() -> None:
                        while True:
                            kind, payload = await inbound.get()
                            async with send_lock:
                                if kind == "audio":
                                    await session.send_realtime_input(
                                        audio=types.Blob(
                                            data=payload,
                                            mime_type="audio/pcm;rate=16000",
                                        )
                                    )
                                else:
                                    # send_client_content avoids Live 1011 that
                                    # send_realtime_input(text=...) triggers here.
                                    await session.send_client_content(
                                        turns=types.Content(
                                            role="user",
                                            parts=[types.Part(text=str(payload))],
                                        ),
                                        turn_complete=True,
                                    )

                    async def downlink() -> None:
                        heard = ""
                        async for response in session.receive():
                            tool_call = getattr(response, "tool_call", None)
                            if tool_call:
                                await handle_tool_call(tool_call)

                            server_content = getattr(response, "server_content", None)
                            if server_content is None:
                                continue

                            input_tx = getattr(
                                server_content, "input_transcription", None
                            )
                            if input_tx and input_tx.text:
                                heard += input_tx.text
                                await websocket.send_json(
                                    {
                                        "type": "transcript",
                                        "text": heard.strip(),
                                        "final": False,
                                    }
                                )

                            if getattr(server_content, "turn_complete", False):
                                if heard.strip():
                                    await websocket.send_json(
                                        {
                                            "type": "transcript",
                                            "text": heard.strip(),
                                            "final": True,
                                        }
                                    )
                                heard = ""

                    up = asyncio.create_task(uplink(), name="live-uplink")
                    down = asyncio.create_task(downlink(), name="live-downlink")
                    done, pending = await asyncio.wait(
                        {up, down}, return_when=asyncio.FIRST_COMPLETED
                    )
                    for t in pending:
                        t.cancel()
                    for t in done:
                        exc = t.exception()
                        if exc:
                            raise exc
                    raise RuntimeError("Live session ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                log.warning(
                    "Live session dropped (%s); reconnecting (attempt %s)",
                    exc,
                    attempt,
                )
                try:
                    await websocket.send_json(
                        {"type": "status", "message": "gemini-reconnecting"}
                    )
                except Exception:  # noqa: BLE001
                    return
                kept_text: list[tuple[str, bytes | str]] = []
                while not inbound.empty():
                    try:
                        kind, payload = inbound.get_nowait()
                        if kind == "text":
                            kept_text.append((kind, payload))
                    except asyncio.QueueEmpty:
                        break
                for item in kept_text:
                    try:
                        inbound.put_nowait(item)
                    except asyncio.QueueFull:
                        break
                await asyncio.sleep(min(1.2 * attempt, 6))

    live_task = asyncio.create_task(run_live_session())
    try:
        await browser_reader()
    except WebSocketDisconnect:
        log.info("Client disconnected; Gemini Live session closed.")
    except Exception:  # noqa: BLE001
        log.exception("Gemini Live proxy error")
        try:
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Gemini Live session failed; see server logs.",
                }
            )
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass
    finally:
        stop.set()
        live_task.cancel()
        try:
            await live_task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
