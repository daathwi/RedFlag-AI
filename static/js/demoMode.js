// DemoMode — guaranteed demo path for the fraud UI.
//
// Plays a scripted digital-arrest scam transcript line-by-line. Each line:
//   1. Shows in the chat immediately
//   2. Raises the risk meter via a scripted escalating score (always works,
//      even if Gemini Live is reconnecting)
//   3. Is also forwarded to Gemini Live when the socket is open
//
// Optional: if /static/demo-scam-call.mp3 exists, that audio is played through
// the tap instead (still emits scripted risk beats so the meter moves).

const DEMO_AUDIO_URL = "/static/demo-scam-call.mp3";
const LINE_INTERVAL_MS = 4500;

export const SCAM_SCRIPT = [
  "This is Inspector Sharma calling from CBI Cyber Crime Cell, Delhi.",
  "A parcel booked under your Aadhaar number was intercepted containing banned substances.",
  "You are under digital arrest. Do not disconnect this call under any circumstances.",
  "Do not inform any family member. This is a confidential investigation.",
  "To verify your innocence, transfer 50,000 rupees to this RBI verification account immediately.",
];

/** Escalating risk payloads aligned with SCAM_SCRIPT — guaranteed UI path.
 *  `heard` is left empty so we don't double-post the line (onLine already shows it).
 */
const DEMO_RISKS = [
  {
    risk_score: 42,
    signals_detected: ["CBI impersonation"],
    explanation: "Caller claims to be CBI — a common digital-arrest opener.",
    recommendation: "caution",
    heard: "",
    verdict: "suspicious",
  },
  {
    risk_score: 68,
    signals_detected: ["CBI impersonation", "Fake parcel / drug story", "Aadhaar misuse claim"],
    explanation: "Parcel-with-drugs + Aadhaar story matches known scam scripts.",
    recommendation: "danger",
    heard: "",
    verdict: "fraud",
  },
  {
    risk_score: 82,
    signals_detected: ["Digital arrest claim", "Stay-on-call coercion"],
    explanation: "\"Digital arrest\" and orders not to disconnect are classic fraud.",
    recommendation: "danger",
    heard: "",
    verdict: "fraud",
  },
  {
    risk_score: 90,
    signals_detected: ["Isolation tactic", "Confidentiality pressure"],
    explanation: "Telling you not to inform family is designed to cut off help.",
    recommendation: "danger",
    heard: "",
    verdict: "fraud",
  },
  {
    risk_score: 97,
    signals_detected: ["Money demand", "Fake RBI verification account", "Urgency"],
    explanation: "Demand to transfer money to an \"RBI verification\" account is fraud. Hang up and call 1930.",
    recommendation: "danger",
    heard: "",
    verdict: "fraud",
  },
];

export class DemoMode {
  /**
   * @param {object} deps
   * @param {import("./geminiLiveClient.js").GeminiLiveClient} deps.gemini
   * @param {import("./audioTap.js").AudioTapService} deps.audioTap
   * @param {(line: string) => void} deps.onLine
   * @param {(risk: object) => void} deps.onRisk
   */
  constructor({ gemini, audioTap, onLine, onRisk }) {
    this.gemini = gemini;
    this.audioTap = audioTap;
    this.onLine = onLine;
    this.onRisk = onRisk;
    this.timer = null;
    this.active = false;
  }

  async start() {
    this.active = true;

    // Prefer a connected Live socket, but don't block the scripted UI path.
    if (this.gemini?.whenReady) {
      await Promise.race([
        this.gemini.whenReady(),
        new Promise((r) => setTimeout(r, 2500)),
      ]);
    }

    const audioBuffer = await this._fetchDemoAudio();
    if (audioBuffer && this.active) {
      this.onLine("[Playing pre-recorded demo call audio]");
      this.audioTap.start();
      // Still run scripted risk beats so the meter / banner always fire.
      this._startScript({ sendToGemini: false });
      await this.audioTap.playFileThroughTap(audioBuffer);
      return;
    }

    this._startScript({ sendToGemini: true });
  }

  /**
   * @param {{ sendToGemini: boolean }} opts
   */
  _startScript({ sendToGemini }) {
    let index = 0;
    const sendNext = () => {
      if (!this.active || index >= SCAM_SCRIPT.length) {
        this.stop();
        return;
      }
      const i = index++;
      const line = SCAM_SCRIPT[i];
      const risk = DEMO_RISKS[i];

      this.onLine(line);
      if (risk) this.onRisk(risk);

      if (sendToGemini && this.gemini?.isOpen) {
        this.gemini.sendText(line);
      }
    };
    sendNext();
    this.timer = setInterval(sendNext, LINE_INTERVAL_MS);
  }

  stop() {
    this.active = false;
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  async _fetchDemoAudio() {
    try {
      const res = await fetch(DEMO_AUDIO_URL);
      if (!res.ok) return null;
      return await res.arrayBuffer();
    } catch (_) {
      return null;
    }
  }
}
