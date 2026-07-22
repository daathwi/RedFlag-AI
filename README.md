# RedFlag AI

Real-time fraud detection for phone/video calls. Two people join a web call via
a shared room link (WebRTC via PeerJS); a silent AI listener (Gemini Live)
analyzes the conversation and shows a risk meter + scam alert **only to the
host** (the potential victim), flagging patterns consistent with "digital
arrest" scams.

- `/` — SaaS-style landing page (problem, benefits, instant "Try" access)
- `/app` — the protected-call app itself (no authentication)

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Put your Gemini API key in `.env` (gitignored):

```
GEMINI_API_KEY=your-key-here
```

## Run

```bash
uvicorn main:app --port 8000
```

Open http://127.0.0.1:8000 for the landing page, or go straight to
http://127.0.0.1:8000/app for the call app.

## Usage

1. **Host (Person A):** click **Start Call**, copy the share link.
2. **Guest (Person B):** open the link in another browser/device — the audio
   call connects automatically. The guest sees a plain call UI only.
3. The host sees the **AI Scam Shield** panel: risk meter (green/yellow/red),
   detected-signal badges, a one-line explanation, and a pulsing red banner
   when the risk score crosses 60.

### Demo Mode (guaranteed demo path)

Toggle **Demo Mode** on the host screen. If `static/demo-scam-call.mp3`
exists, it is streamed through the same audio pipeline; otherwise a hardcoded
5-line scam transcript is fed to Gemini as text, one line every 4 seconds.
Either way the exact same Gemini session and risk UI are exercised — no second
device needed.

### Live audio analysis

With Demo Mode off and a guest connected, the host's browser mixes both audio
streams (local mic + remote) with the Web Audio API, downsamples to 16 kHz
PCM16, and streams ~2.5 s chunks to the backend, which forwards them to a
Gemini Live session. The API key never leaves the server.

## Architecture

- `main.py` — FastAPI: serves the SPA and proxies `/ws/analyze` (browser ⇄
  Gemini Live, one session per call).
- `static/js/callRoom.js` — PeerJS signaling + call UI logic (host/guest roles).
- `static/js/audioTap.js` — mic + remote stream mixing, PCM16 chunking.
- `static/js/geminiLiveClient.js` — browser WebSocket client to the proxy.
- `static/js/riskPanel.js` — risk meter, badges, alert banner.
- `static/js/demoMode.js` — demo toggle fallback (mp3 or scripted transcript).

## Notes / limitations (by design)

- Uses PeerJS's free public signaling server; no TURN — fine for same-network
  local demos.
- No auth, no persistence, no mobile optimization.
- If the model returns malformed JSON or the API errors, the UI keeps the last
  known risk state and logs the problem instead of crashing.
- If you're ever unsure about a call: hang up and dial the national cybercrime
  helpline **1930**.
