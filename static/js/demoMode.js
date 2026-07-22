// DemoMode — guaranteed-to-work fallback for recorded demos.
//
// Preference order when toggled on:
//   1. If /static/demo-scam-call.mp3 exists, play it through the same
//      AudioTapService pipeline (real audio → PCM16 → Gemini).
//   2. Otherwise, feed the hardcoded scam-script transcript line-by-line to
//      Gemini as text, one line every LINE_INTERVAL_MS.
// Both paths drive the exact same GeminiLiveClient session and RiskPanel.

const DEMO_AUDIO_URL = "/static/demo-scam-call.mp3";
const LINE_INTERVAL_MS = 4000;

export const SCAM_SCRIPT = [
  "This is Inspector Sharma calling from CBI Cyber Crime Cell, Delhi.",
  "A parcel booked under your Aadhaar number was intercepted containing banned substances.",
  "You are under digital arrest. Do not disconnect this call under any circumstances.",
  "Do not inform any family member. This is a confidential investigation.",
  "To verify your innocence, transfer 50,000 rupees to this RBI verification account immediately.",
];

export class DemoMode {
  /**
   * @param {object} deps
   * @param {import("./geminiLiveClient.js").GeminiLiveClient} deps.gemini
   * @param {import("./audioTap.js").AudioTapService} deps.audioTap
   * @param {(line: string) => void} deps.onLine shows the "spoken" line in the UI
   */
  constructor({ gemini, audioTap, onLine }) {
    this.gemini = gemini;
    this.audioTap = audioTap;
    this.onLine = onLine;
    this.timer = null;
    this.active = false;
  }

  async start() {
    this.active = true;

    const audioBuffer = await this._fetchDemoAudio();
    if (audioBuffer) {
      this.onLine("[Playing pre-recorded demo call audio]");
      this.audioTap.start();
      await this.audioTap.playFileThroughTap(audioBuffer);
      return;
    }

    // Text-transcript fallback: send one scripted line every 4 s.
    let index = 0;
    const sendNext = () => {
      if (!this.active || index >= SCAM_SCRIPT.length) {
        this.stop();
        return;
      }
      const line = SCAM_SCRIPT[index++];
      this.onLine(line);
      this.gemini.sendText(line);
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
