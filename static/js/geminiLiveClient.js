// GeminiLiveClient — browser ↔ FastAPI /ws/analyze → Gemini Live.
//
// Server owns the Live session. Audio streams in realtime; transcripts and
// risk updates (via Live function calls) stream back. Heartbeats + reconnect
// keep the browser↔server socket alive on flaky hosts (e.g. Render).
//
// Outbound:
//   - binary ArrayBuffer  → PCM16 mono @ 16 kHz call audio
//   - JSON {type:"text"}  → demo / speech-capture lines
//   - JSON {type:"ping"}  → keepalive
// Inbound:
//   - {type:"transcript", text, final}
//   - {type:"risk", data}
//   - {type:"status"|"error"|"pong", ...}

const PING_MS = 15000;
const RECONNECT_MS = 1200;

export class GeminiLiveClient {
  /**
   * @param {object} handlers
   * @param {(risk: object) => void} handlers.onRisk
   * @param {(msg: string, level: "ok"|"warn"|"err") => void} handlers.onStatus
   * @param {(text: string, final: boolean) => void} [handlers.onTranscript]
   */
  constructor({ onRisk, onStatus, onTranscript }) {
    this.onRisk = onRisk;
    this.onStatus = onStatus;
    this.onTranscript = onTranscript || (() => {});
    this.ws = null;
    this.closedByUser = false;
    this._pingTimer = null;
    this._reconnectTimer = null;
    this._readyWaiters = [];
  }

  get isOpen() {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  /** Resolves once the AI WebSocket is open (or immediately if already open). */
  whenReady() {
    if (this.isOpen) return Promise.resolve();
    return new Promise((resolve) => this._readyWaiters.push(resolve));
  }

  _notifyReady() {
    const waiters = this._readyWaiters.splice(0);
    waiters.forEach((r) => r());
  }

  connect() {
    this.closedByUser = false;
    this._openSocket();
  }

  _openSocket() {
    if (this.closedByUser) return;
    if (
      this.ws &&
      (this.ws.readyState === WebSocket.OPEN ||
        this.ws.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    const proto = location.protocol === "https:" ? "wss" : "ws";
    this.onStatus("Connecting Gemini Live…", "warn");
    const ws = new WebSocket(`${proto}://${location.host}/ws/analyze`);
    ws.binaryType = "arraybuffer";
    this.ws = ws;

    ws.onopen = () => {
      this._startPing();
      this._notifyReady();
    };

    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (err) {
        console.warn("[Live] non-JSON server frame:", event.data);
        return;
      }
      switch (msg.type) {
        case "pong":
          break;
        case "transcript":
          this.onTranscript(msg.text || "", Boolean(msg.final));
          break;
        case "risk":
          this.onRisk(msg.data);
          break;
        case "status":
          if (msg.message === "gemini-reconnecting") {
            this.onStatus("Gemini Live reconnecting…", "warn");
          } else {
            this.onStatus("Gemini Live active", "ok");
          }
          break;
        case "error":
          console.error("[Live] server error:", msg.message);
          this.onStatus(msg.message, "err");
          break;
        default:
          break;
      }
    };

    ws.onerror = (err) => console.error("[Live] websocket error:", err);

    ws.onclose = () => {
      this._stopPing();
      if (this.ws === ws) this.ws = null;
      if (this.closedByUser) return;
      this.onStatus("Reconnecting Gemini Live…", "warn");
      clearTimeout(this._reconnectTimer);
      this._reconnectTimer = setTimeout(() => this._openSocket(), RECONNECT_MS);
    };
  }

  _startPing() {
    this._stopPing();
    this._pingTimer = setInterval(() => {
      if (this.isOpen) {
        try {
          this.ws.send(JSON.stringify({ type: "ping" }));
        } catch (_) {
          /* ignore */
        }
      }
    }, PING_MS);
  }

  _stopPing() {
    if (this._pingTimer) {
      clearInterval(this._pingTimer);
      this._pingTimer = null;
    }
  }

  /** @param {ArrayBuffer} pcm16Chunk mono PCM16 @ 16 kHz */
  sendAudioChunk(pcm16Chunk) {
    if (this.isOpen) this.ws.send(pcm16Chunk);
  }

  /** @param {string} line demo-mode / speech-capture text */
  sendText(line) {
    if (this.isOpen) this.ws.send(JSON.stringify({ type: "text", text: line }));
  }

  close() {
    this.closedByUser = true;
    clearTimeout(this._reconnectTimer);
    this._stopPing();
    this.ws?.close();
    this.ws = null;
  }
}
