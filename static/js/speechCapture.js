// SpeechCapture — browser speech-to-text for what the host says on the call.
// Finals are shown in the AI chat pane and forwarded to Gemini as text turns.

export class SpeechCapture {
  /**
   * @param {(text: string) => void} onFinal
   */
  constructor(onFinal) {
    this.onFinal = onFinal;
    this.recognition = null;
    this._running = false;
  }

  start() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      console.warn("[Speech] Web Speech API not available in this browser.");
      return false;
    }
    if (this.recognition) return true;

    this.recognition = new SpeechRecognition();
    this.recognition.continuous = true;
    this.recognition.interimResults = false;
    this.recognition.lang = "en-IN";

    this.recognition.onresult = (event) => {
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const result = event.results[i];
        if (!result.isFinal) continue;
        const text = result[0]?.transcript?.trim();
        if (text) this.onFinal(text);
      }
    };

    this.recognition.onerror = (event) => {
      if (event.error !== "no-speech" && event.error !== "aborted") {
        console.warn("[Speech]", event.error);
      }
    };

    this.recognition.onend = () => {
      if (this._running) {
        try {
          this.recognition.start();
        } catch (_) {
          /* already started */
        }
      }
    };

    this._running = true;
    try {
      this.recognition.start();
    } catch (err) {
      console.warn("[Speech] could not start:", err);
      return false;
    }
    return true;
  }

  stop() {
    this._running = false;
    try {
      this.recognition?.stop();
    } catch (_) {
      /* ignore */
    }
    this.recognition = null;
  }
}
