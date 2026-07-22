"""Digital Arrest Scam Shield — FastAPI backend.

Serves the single-page frontend and exposes a WebSocket endpoint that accepts
call audio (PCM16 @ 16 kHz binary frames) or transcript text (JSON frames).

Audio is buffered into short utterances and scored with Gemini generateContent
(multimodal audio → JSON). This avoids the flaky Gemini Live WebSocket, which
on Render often dies after the first couple of turns (keepalive timeouts).

The browser never sees the API key: it talks only to this server.
"""

import asyncio
import io
import json
import logging
import os
import re
import time
import wave
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scam-shield")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_TEXT_MODEL = os.getenv("GEMINI_TEXT_MODEL", "gemini-flash-latest")

# Utterance segmentation for call audio (PCM16 mono @ 16 kHz).
# Short clips = near-realtime chat updates without Gemini Live WebSockets.
PCM_RATE = 16000
PCM_BYTES_PER_SEC = PCM_RATE * 2
FLUSH_SPEECH_SEC = 1.25  # analyze while still talking
MIN_SPEECH_SEC = 0.45
SILENCE_FLUSH_SEC = 0.55  # flush quickly after a pause
MAX_IN_FLIGHT = 2  # parallel Gemini HTTP calls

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

You may receive either (a) a short audio clip from the live call, or (b) a text transcript update. Respond ONLY with a JSON object in this exact schema, no other text:
{
  "risk_score": <integer 0-100>,
  "signals_detected": [<array of short strings>],
  "explanation": "<one sentence, plain language verdict for the user>",
  "recommendation": "safe" | "caution" | "danger",
  "heard": "<exact or close transcription of what was just said in THIS segment; empty string if silence/unclear>",
  "verdict": "safe" | "suspicious" | "fraud"
}

Keep risk_score cumulative and contextual across the call — don't reset to 0 just because one segment sounded calm if strong prior signals were detected. Use the prior transcript for context when provided.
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
    # Render health checks send HEAD /; avoid noisy 405s.
    return Response(status_code=200)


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


def _pcm16_to_wav(pcm16: bytes, sample_rate: int = PCM_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)
    return buf.getvalue()


def _is_mostly_silent(pcm16: bytes, threshold: int = 180) -> bool:
    """True when a PCM16 mono chunk is near-silence."""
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


@app.websocket("/ws/analyze")
async def ws_analyze(websocket: WebSocket) -> None:
    """Per-call analysis: chunked audio → generateContent, plus text/demo lines."""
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

    transcript: list[str] = []
    publish_lock = asyncio.Lock()
    http_sem = asyncio.Semaphore(MAX_IN_FLIGHT)
    audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=32)
    stop = asyncio.Event()

    await websocket.send_json({"type": "status", "message": "gemini-session-open"})

    async def publish_risk(risk: dict) -> None:
        heard = (risk.get("heard") or "").strip()
        if heard:
            transcript.append(heard)
            await websocket.send_json(
                {"type": "transcript", "text": heard, "final": True}
            )
        await websocket.send_json({"type": "risk", "data": risk})

    async def analyze_text_update(line: str) -> None:
        async with publish_lock:
            transcript.append(line)
            convo = "\n".join(transcript[-40:])
        async with http_sem:
            response = await client.aio.models.generate_content(
                model=GEMINI_TEXT_MODEL,
                contents=(
                    "Prior call transcript (for context):\n"
                    f"{convo}\n\n"
                    "The newest line was just added. Score the call now."
                ),
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                ),
            )
        risk = _extract_risk_json(response.text or "")
        if risk is not None:
            if (risk.get("heard") or "").strip() == line.strip():
                risk = {**risk, "heard": ""}
            async with publish_lock:
                await websocket.send_json({"type": "risk", "data": risk})
        else:
            log.warning("Unparseable Gemini response: %r", (response.text or "")[:300])
            await websocket.send_json(
                {"type": "parse_error", "raw": (response.text or "")[:300]}
            )

    async def analyze_audio_clip(pcm16: bytes) -> None:
        if len(pcm16) < int(PCM_BYTES_PER_SEC * MIN_SPEECH_SEC):
            return
        wav_bytes = _pcm16_to_wav(pcm16)
        async with publish_lock:
            prior = "\n".join(transcript[-40:]) or "(none yet)"
        prompt = (
            "Prior call transcript (for cumulative context):\n"
            f"{prior}\n\n"
            "Transcribe THIS audio segment into \"heard\", then score the full "
            "call so far. If the clip is silence or noise, set heard to \"\" "
            "and keep the previous risk trajectory."
        )
        try:
            async with http_sem:
                response = await client.aio.models.generate_content(
                    model=GEMINI_TEXT_MODEL,
                    contents=[
                        types.Content(
                            role="user",
                            parts=[
                                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                                types.Part.from_text(text=prompt),
                            ],
                        )
                    ],
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("Audio analysis HTTP failed: %s", exc)
            return
        text = response.text or ""
        risk = _extract_risk_json(text)
        if risk is not None:
            async with publish_lock:
                await publish_risk(risk)
        else:
            log.warning("Unparseable audio analysis: %r", text[:300])
            await websocket.send_json({"type": "parse_error", "raw": text[:300]})

    def schedule(coro) -> None:
        task = asyncio.create_task(coro)
        task.add_done_callback(
            lambda t: t.exception()
            and log.warning("Analysis task failed: %s", t.exception())
        )

    def handle_text_frame(raw: str) -> None:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return
        msg_type = payload.get("type")
        if msg_type == "ping":
            schedule(websocket.send_json({"type": "pong"}))
            return
        if msg_type == "text" and payload.get("text"):
            schedule(analyze_text_update(str(payload["text"])))

    async def audio_worker() -> None:
        """Segment incoming speech and score each clip via generateContent HTTP."""
        buf = bytearray()
        last_voice = 0.0
        while not stop.is_set():
            try:
                item = await asyncio.wait_for(audio_queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                item = None

            now = time.monotonic()
            if item:
                buf.extend(item)
                last_voice = now

            speech_sec = len(buf) / PCM_BYTES_PER_SEC
            quiet_for = now - last_voice if last_voice else 0.0
            flush = False
            if speech_sec >= FLUSH_SPEECH_SEC:
                flush = True
            elif (
                buf
                and item is None
                and quiet_for >= SILENCE_FLUSH_SEC
                and speech_sec >= MIN_SPEECH_SEC
            ):
                flush = True

            if flush:
                clip = bytes(buf)
                buf.clear()
                schedule(analyze_audio_clip(clip))

        if len(buf) >= int(PCM_BYTES_PER_SEC * MIN_SPEECH_SEC):
            await analyze_audio_clip(bytes(buf))

    async def browser_reader() -> None:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            if message.get("bytes") is not None:
                chunk = message["bytes"]
                if _is_mostly_silent(chunk):
                    continue
                if audio_queue.full():
                    try:
                        audio_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    audio_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass
            elif message.get("text"):
                handle_text_frame(message["text"])

    worker = asyncio.create_task(audio_worker())
    try:
        await browser_reader()
    except WebSocketDisconnect:
        log.info("Client disconnected; analysis session closed.")
    except Exception:  # noqa: BLE001
        log.exception("Analysis session error")
        try:
            await websocket.send_json(
                {"type": "error", "message": "Analysis session failed; see server logs."}
            )
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass
    finally:
        stop.set()
        worker.cancel()
        try:
            await worker
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
