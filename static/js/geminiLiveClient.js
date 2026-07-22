// GeminiLiveClient — browser side.
//
// Connects to the FastAPI WebSocket proxy at /ws/analyze. The server owns the
// actual Gemini Live session (one per socket) so the API key never reaches
// the browser.
//
// Outbound frames:
//   - binary ArrayBuffer  → raw PCM16 mono @ 16 kHz call audio
//   - JSON {type:"text"}  → demo-mode / speech-capture text
// Inbound frames (JSON):
//   - {type:"transcript", text, final}  → live call transcription
//   - {type:"risk", data:{...}}
//   - {type:"status"|"error"|"parse_error", ...}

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
  }

  get isOpen() {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  connect() {
    if (this.ws) return;
    this.closedByUser = false;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    this.ws = new WebSocket(`${proto}://${location.host}/ws/analyze`);
    this.ws.binaryType = "arraybuffer";
    this.onStatus("Connecting AI listener…", "warn");

    this.ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (err) {
        console.warn("[Gemini] non-JSON server frame:", event.data);
        return;
      }
      switch (msg.type) {
        case "transcript":
          this.onTranscript(msg.text || "", Boolean(msg.final));
          break;
        case "risk":
          this.onRisk(msg.data);
          break;
        case "status":
          if (msg.message === "text-only-fallback") {
            this.onStatus("Text-only mode — live audio off", "warn");
          } else if (msg.message === "gemini-reconnecting") {
            this.onStatus("Reconnecting AI listener…", "warn");
          } else {
            this.onStatus("AI listener active", "ok");
          }
          break;
        case "parse_error":
          // Model returned something unparseable — keep last known risk state.
          console.warn("[Gemini] unparseable model output:", msg.raw);
          break;
        case "error":
          console.error("[Gemini] server error:", msg.message);
          this.onStatus(msg.message, "err");
          break;
      }
    };

    this.ws.onerror = (err) => console.error("[Gemini] websocket error:", err);
    this.ws.onclose = () => {
      this.ws = null;
      if (!this.closedByUser) this.onStatus("AI listener disconnected", "err");
    };
  }

  /** @param {ArrayBuffer} pcm16Chunk mono PCM16 @ 16 kHz */
  sendAudioChunk(pcm16Chunk) {
    if (this.isOpen) this.ws.send(pcm16Chunk);
  }

  /** @param {string} line demo-mode transcript text */
  sendText(line) {
    if (this.isOpen) this.ws.send(JSON.stringify({ type: "text", text: line }));
  }

  close() {
    this.closedByUser = true;
    this.ws?.close();
    this.ws = null;
  }
}
