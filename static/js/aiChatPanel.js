// AiChatPanel — right-pane fraud analyst: live chat + compact risk meter (host only).

const BANNER_THRESHOLD = 60;
const MAX_MESSAGES = 8;

export class AiChatPanel {
  constructor() {
    this.feed = document.getElementById("ai-chat-feed");
    this.fill = document.getElementById("risk-meter-fill");
    this.scoreLabel = document.getElementById("risk-score-label");
    this.meterTrack = document.querySelector(".meter-track--segmented");
    this.banner = document.getElementById("scam-banner");
    this.aiStatus = document.getElementById("ai-status");
    this.aiStatusDot = document.getElementById("ai-status-dot");
    this.aiStatusStrip = document.getElementById("ai-status-strip");
    this.recommendationChip = document.getElementById("recommendation-chip");
    this.peakScore = 0;
    this._lastHeard = "";
  }

  setAiStatus(message, level) {
    this.aiStatus.textContent = message;
    this.aiStatusDot.className = `status-dot ${level || ""}`;
    if (this.aiStatusStrip) {
      this.aiStatusStrip.className = `ai-listening status-strip--${level || "idle"}`;
    }
  }

  /** @param {"you"|"caller"} role */
  addSpeechBubble(role, text) {
    const label = role === "you" ? "You" : "On call";
    this._appendBubble("speech", label, text, role);
  }

  /** @param {object} risk */
  addVerdict(risk) {
    const score = Math.max(0, Math.min(100, risk.risk_score | 0));
    this.peakScore = Math.max(this.peakScore, score);
    this._updateMeter(score, risk.recommendation);

    const heard = (risk.heard || "").trim();
    if (heard && heard !== this._lastHeard) {
      this._lastHeard = heard;
      this._appendBubble("speech", "On call", heard, "caller");
    }

    const verdict = this._verdictLabel(risk);
    const body = risk.explanation || "Analyzing…";
    const signals = (risk.signals_detected || []).slice(0, 3).join(" · ");
    const detail = signals ? `${body}\n${signals}` : body;
    this._appendBubble("ai", verdict, detail, this._verdictClass(risk, score));

    if (this.peakScore > BANNER_THRESHOLD) {
      this.banner.classList.remove("hidden");
      document.body.classList.add("has-scam-banner");
    }
  }

  reset() {
    this.peakScore = 0;
    this._lastHeard = "";
    if (this.feed) this.feed.innerHTML = "";
    this._updateMeter(0, "safe");
    this.banner.classList.add("hidden");
    document.body.classList.remove("has-scam-banner");
    this._appendBubble(
      "ai",
      "Listening",
      "I will flag digital arrest scam patterns as you speak.",
      "safe"
    );
  }

  _updateMeter(score, recommendation) {
    if (this.fill) {
      this.fill.style.width = `${score}%`;
      this.fill.className = "meter-fill " + colorClass(score);
    }
    if (this.scoreLabel) {
      this.scoreLabel.textContent = String(score);
    }
    if (this.meterTrack) this.meterTrack.setAttribute("aria-valuenow", String(score));
    this._setRecommendation(recommendation, score);
  }

  _setRecommendation(rec, score) {
    if (!this.recommendationChip) return;
    const level =
      rec === "danger" || score > 60 ? "danger" : rec === "caution" || score > 30 ? "caution" : "safe";
    const labels = { safe: "Safe", caution: "Caution", danger: "Fraud risk" };
    this.recommendationChip.textContent = labels[level] || "Caution";
    this.recommendationChip.className = `pill pill-verdict pill-verdict--${level}`;
    this.recommendationChip.classList.remove("hidden");
  }

  _verdictLabel(risk) {
    const v = (risk.verdict || risk.recommendation || "").toLowerCase();
    if (v === "fraud" || v === "danger") return "Likely fraud";
    if (v === "suspicious" || v === "caution") return "Suspicious";
    return "Looks safe";
  }

  _verdictClass(risk, score) {
    const v = (risk.verdict || risk.recommendation || "").toLowerCase();
    if (v === "fraud" || v === "danger" || score > 60) return "danger";
    if (v === "suspicious" || v === "caution" || score > 30) return "caution";
    return "safe";
  }

  _appendBubble(kind, title, text, tone) {
    if (!this.feed || !text) return;

    const row = document.createElement("div");
    if (kind === "ai") {
      row.className = `chat-row chat-row--ai chat-tone--${tone}`;
    } else {
      row.className = `chat-row chat-row--speech chat-from--${tone}`;
    }

    const meta = document.createElement("div");
    meta.className = "chat-meta";
    meta.textContent = title;

    const bubble = document.createElement("div");
    bubble.className = "chat-bubble";
    bubble.textContent = text;

    row.append(meta, bubble);
    this.feed.appendChild(row);

    while (this.feed.children.length > MAX_MESSAGES) {
      this.feed.removeChild(this.feed.firstChild);
    }
  }
}

function colorClass(score) {
  if (score <= 30) return "risk-green";
  if (score <= 60) return "risk-yellow";
  return "risk-red";
}
