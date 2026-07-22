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
# Live API models are all native-audio now (no TEXT response modality), so the
# live session is used only to transcribe call audio; risk analysis happens in
# a separate text model via generateContent.
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-2.5-flash-native-audio-latest")
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-flash-latest")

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

You will be given the transcript of the call so far. Respond ONLY with a JSON object in this exact schema, no other text:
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
    """Per-call analysis pipeline.

    Current Live API models are native-audio only (no TEXT response modality),
    so the Live session is used purely to transcribe incoming call audio.
    Each completed utterance is appended to a rolling transcript, which is
    scored by a regular text model (generateContent, JSON output). Demo-mode
    text lines go straight to the text model without touching the Live session.

    The Live WebSocket to Google is flaky on some hosts (keepalive timeouts).
    Audio is queued from the browser and the Live session is auto-reconnected
    instead of permanently dropping to text-only after the first failure.
    """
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

    transcript: list[str] = []
    analysis_lock = asyncio.Lock()
    # Bounded queue: if Live is reconnecting, drop oldest chunks rather than
    # buffering minutes of stale audio.
    audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=12)
    stop = asyncio.Event()

    async def analyze_transcript() -> None:
        convo = "\n".join(transcript[-40:])
        async with analysis_lock:
            response = await client.aio.models.generate_content(
                model=GEMINI_TEXT_MODEL,
                contents=f"Call transcript so far:\n{convo}",
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                ),
            )
        text = response.text or ""
        risk = _extract_risk_json(text)
        if risk is not None:
            await websocket.send_json({"type": "risk", "data": risk})
        else:
            log.warning("Unparseable Gemini response: %r", text[:300])
            await websocket.send_json({"type": "parse_error", "raw": text[:300]})

    def schedule_analysis() -> None:
        task = asyncio.create_task(analyze_transcript())
        task.add_done_callback(
            lambda t: t.exception()
            and log.warning("Risk analysis failed: %s", t.exception())
        )

    def handle_text_frame(raw: str) -> None:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return
        if payload.get("type") == "text" and payload.get("text"):
            transcript.append(str(payload["text"]))
            schedule_analysis()

    def enqueue_audio(chunk: bytes) -> None:
        if _is_mostly_silent(chunk):
            return
        if audio_queue.full():
            try:
                audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            audio_queue.put_nowait(chunk)
        except asyncio.QueueFull:
            pass

    async def browser_reader() -> None:
        """Always keep reading the browser socket so text/demo still work
        while Live is reconnecting."""
        while not stop.is_set():
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            if message.get("bytes") is not None:
                enqueue_audio(message["bytes"])
            elif message.get("text"):
                handle_text_frame(message["text"])

    live_config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=types.Content(
            parts=[
                types.Part(
                    text="You are a silent call monitor. Never engage with the "
                    "conversation. Reply with only the word: ok."
                )
            ]
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
    )

    async def run_live_session() -> None:
        attempt = 0
        while not stop.is_set():
            try:
                async with client.aio.live.connect(
                    model=GEMINI_LIVE_MODEL, config=live_config
                ) as session:
                    attempt = 0
                    await websocket.send_json(
                        {"type": "status", "message": "gemini-session-open"}
                    )

                    async def uplink() -> None:
                        while True:
                            chunk = await audio_queue.get()
                            await session.send_realtime_input(
                                audio=types.Blob(
                                    data=chunk, mime_type="audio/pcm;rate=16000"
                                )
                            )

                    async def downlink() -> None:
                        heard = ""
                        async for response in session.receive():
                            server_content = getattr(response, "server_content", None)
                            if server_content is None:
                                continue
                            input_tx = getattr(server_content, "input_transcription", None)
                            if input_tx and input_tx.text:
                                heard += input_tx.text
                                await websocket.send_json(
                                    {
                                        "type": "transcript",
                                        "text": heard.strip(),
                                        "final": False,
                                    }
                                )
                            if (
                                getattr(server_content, "turn_complete", False)
                                and heard.strip()
                            ):
                                line = heard.strip()
                                transcript.append(line)
                                await websocket.send_json(
                                    {"type": "transcript", "text": line, "final": True}
                                )
                                heard = ""
                                schedule_analysis()

                    uplink_t = asyncio.create_task(uplink())
                    downlink_t = asyncio.create_task(downlink())
                    done, pending = await asyncio.wait(
                        {uplink_t, downlink_t}, return_when=asyncio.FIRST_EXCEPTION
                    )
                    for task in pending:
                        task.cancel()
                    for task in done:
                        exc = task.exception()
                        if exc:
                            raise exc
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
                # Drain stale audio so we don't replay a backlog after reconnect.
                while not audio_queue.empty():
                    try:
                        audio_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                await asyncio.sleep(min(1.5 * attempt, 8))

    try:
        live_task = asyncio.create_task(run_live_session())
        try:
            await browser_reader()
        finally:
            stop.set()
            live_task.cancel()
            try:
                await live_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
    except WebSocketDisconnect:
        log.info("Client disconnected; Gemini session closed.")
    except Exception:  # noqa: BLE001 — never crash the server on one session
        log.exception("Gemini session error")
        try:
            await websocket.send_json(
                {"type": "error", "message": "Gemini session failed; see server logs."}
            )
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass


def _is_mostly_silent(pcm16: bytes, threshold: int = 180) -> bool:
    """True when a PCM16 mono chunk is near-silence (skip sending to Live)."""
    if len(pcm16) < 4:
        return True
    # Sample every 8th int16 for a cheap RMS estimate.
    total = 0
    count = 0
    for i in range(0, len(pcm16) - 1, 16):
        sample = int.from_bytes(pcm16[i : i + 2], "little", signed=True)
        total += sample * sample
        count += 1
    if count == 0:
        return True
    rms = (total / count) ** 0.5
    return rms < threshold


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
