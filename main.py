"""Digital Arrest Scam Shield — FastAPI backend.

Serves the single-page frontend and exposes a WebSocket endpoint that proxies
call audio (PCM16 @ 16 kHz binary frames) or transcript text (JSON frames) to a
Gemini Live session. One Gemini Live session is opened per WebSocket connection
(i.e. per call / per demo run) and closed when the socket closes.

The browser never sees the API key: it talks only to this server.
"""

import asyncio
import json
import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scam-shield")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# gemini-2.0-flash-live-001 is the current GA Live API model; override via .env
# if a newer native-audio live model is available on your key.
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-2.0-flash-live-001")

SYSTEM_INSTRUCTION = """\
You are a real-time fraud detection assistant silently listening to a live phone/video call. You are NOT a participant — do not speak to anyone on the call. Your only job is to analyze the conversation for signs of a 'digital arrest' scam, a common fraud in India where callers impersonate police/CBI/ED/Customs/RBI officials and coerce victims into transferring money.

Watch for these signals:
- Caller claims to be a police officer, CBI, ED, Customs, or RBI official
- Threats of arrest, warrant, or legal action
- Instructions to stay on video call continuously and not disconnect
- Instructions to isolate from family/friends ("don't tell anyone", "this is confidential")
- Requests for money transfer, OTP, bank account details, or a "verification deposit"
- Urgency and fear-based pressure ("your account will be frozen", "you'll be arrested in 10 minutes")
- Fake case numbers, parcel/courier/drug seizure stories, Aadhaar misuse claims

After each audio segment or text the user spoke, respond ONLY with a JSON object in this exact schema, no other text:
{
  "risk_score": <integer 0-100>,
  "signals_detected": [<array of short strings>],
  "explanation": "<one sentence, plain language verdict for the user>",
  "recommendation": "safe" | "caution" | "danger",
  "heard": "<short quote or paraphrase of what was just said on the call, both parties if audible; empty string if unclear>",
  "verdict": "safe" | "suspicious" | "fraud"
}

Keep risk_score cumulative and contextual across the call — don't reset to 0 just because one segment sounded calm if strong prior signals were detected.
"""

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="RedFlag AI")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", response_class=HTMLResponse)
async def landing() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "landing.html").read_text(encoding="utf-8"))


@app.get("/app", response_class=HTMLResponse)
async def call_app() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


def _extract_risk_json(text: str):
    """Parse the model's response into the risk dict, tolerating code fences
    and stray prose. Returns None if no valid object can be recovered."""
    candidate = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", candidate, re.DOTALL)
    if fence:
        candidate = fence.group(1).strip()
    if not candidate.startswith("{"):
        brace = re.search(r"\{.*\}", candidate, re.DOTALL)
        if not brace:
            return None
        candidate = brace.group(0)
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "risk_score" not in data:
        return None
    try:
        score = int(data.get("risk_score", 0))
    except (TypeError, ValueError):
        return None
    signals = data.get("signals_detected") or []
    if not isinstance(signals, list):
        signals = [str(signals)]
    return {
        "risk_score": max(0, min(100, score)),
        "signals_detected": [str(s) for s in signals],
        "explanation": str(data.get("explanation", "")),
        "recommendation": str(data.get("recommendation", "caution")),
        "heard": str(data.get("heard", "") or ""),
        "verdict": str(data.get("verdict", data.get("recommendation", "caution"))),
    }


@app.websocket("/ws/analyze")
async def ws_analyze(websocket: WebSocket) -> None:
    await websocket.accept()

    if not GEMINI_API_KEY:
        await websocket.send_json(
            {"type": "error", "message": "GEMINI_API_KEY is not set on the server (.env)."}
        )
        await websocket.close()
        return

    # Imported lazily so the call UI still works if google-genai is missing.
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    config = types.LiveConnectConfig(
        response_modalities=["TEXT"],
        system_instruction=types.Content(parts=[types.Part(text=SYSTEM_INSTRUCTION)]),
    )

    try:
        async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
            await websocket.send_json({"type": "status", "message": "gemini-session-open"})

            async def browser_to_gemini() -> None:
                while True:
                    message = await websocket.receive()
                    if message.get("type") == "websocket.disconnect":
                        raise WebSocketDisconnect(message.get("code", 1000))
                    if message.get("bytes") is not None:
                        # Binary frames are raw PCM16 mono @ 16 kHz from the
                        # browser-side audio tap.
                        await session.send_realtime_input(
                            audio=types.Blob(
                                data=message["bytes"], mime_type="audio/pcm;rate=16000"
                            )
                        )
                    elif message.get("text"):
                        try:
                            payload = json.loads(message["text"])
                        except json.JSONDecodeError:
                            continue
                        if payload.get("type") == "text" and payload.get("text"):
                            # Demo-mode transcript line: send as a complete turn
                            # so the model responds immediately.
                            await session.send_client_content(
                                turns=types.Content(
                                    role="user",
                                    parts=[types.Part(text=payload["text"])],
                                ),
                                turn_complete=True,
                            )

            async def gemini_to_browser() -> None:
                buffer = ""
                async for response in session.receive():
                    if response.text:
                        buffer += response.text
                    server_content = getattr(response, "server_content", None)
                    if server_content and getattr(server_content, "turn_complete", False):
                        text, buffer = buffer, ""
                        if not text.strip():
                            continue
                        risk = _extract_risk_json(text)
                        if risk is not None:
                            await websocket.send_json({"type": "risk", "data": risk})
                        else:
                            log.warning("Unparseable Gemini response: %r", text[:300])
                            await websocket.send_json(
                                {"type": "parse_error", "raw": text[:300]}
                            )

            uplink = asyncio.create_task(browser_to_gemini())
            downlink = asyncio.create_task(gemini_to_browser())
            done, pending = await asyncio.wait(
                {uplink, downlink}, return_when=asyncio.FIRST_EXCEPTION
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc
    except WebSocketDisconnect:
        log.info("Client disconnected; Gemini session closed.")
    except Exception:  # noqa: BLE001 — never crash the server on one session
        log.exception("Gemini Live session error")
        try:
            await websocket.send_json(
                {"type": "error", "message": "Gemini session failed; see server logs."}
            )
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
