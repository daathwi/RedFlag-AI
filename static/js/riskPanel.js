// RiskPanel — renders the risk meter, signal badges, explanation, and the
// prominent scam-alert banner. Instantiated ONLY on the host side.

const BANNER_THRESHOLD = 60;

export class RiskPanel {
  constructor() {
    this.fill = document.getElementById("risk-meter-fill");
    this.scoreLabel = document.getElementById("risk-score-label");
    this.meterTrack = document.querySelector(".meter-track--segmented");
    this.badges = document.getElementById("signal-badges");
    this.signalsEmpty = document.getElementById("signals-empty");
    this.explanation = document.getElementById("risk-explanation");
    this.banner = document.getElementById("scam-banner");
    this.aiStatus = document.getElementById("ai-status");
    this.aiStatusDot = document.getElementById("ai-status-dot");
    this.aiStatusStrip = document.getElementById("ai-status-strip");
    this.recommendationChip = document.getElementById("recommendation-chip");
    this.peakScore = 0;
  }

  setAiStatus(message, level) {
    this.aiStatus.textContent = message;
    this.aiStatusDot.className = `status-dot ${level || ""}`;
    this.aiStatusStrip.className = `status-strip status-strip--ai status-strip--${level || "idle"}`;
  }

  /** @param {{risk_score:number, signals_detected:string[], explanation:string, recommendation:string}} risk */
  update(risk) {
    const score = Math.max(0, Math.min(100, risk.risk_score | 0));
    this.peakScore = Math.max(this.peakScore, score);

    this.fill.style.width = `${score}%`;
    this.fill.className = "meter-fill " + colorClass(score);
    this.scoreLabel.innerHTML = `${score} <span class="risk-score-denom">/ 100</span>`;
    if (this.meterTrack) {
      this.meterTrack.setAttribute("aria-valuenow", String(score));
    }

    const signals = risk.signals_detected || [];
    this.badges.innerHTML = "";
    for (const signal of signals) {
      const chip = document.createElement("span");
      chip.className = "badge";
      chip.textContent = signal;
      this.badges.appendChild(chip);
    }
    if (this.signalsEmpty) {
      this.signalsEmpty.classList.toggle("hidden", signals.length > 0);
    }

    this.explanation.textContent = risk.explanation || "";
    this._setRecommendation(risk.recommendation, score);

    if (this.peakScore > BANNER_THRESHOLD) {
      this.banner.classList.remove("hidden");
      document.body.classList.add("has-scam-banner");
    }
  }

  _setRecommendation(rec, score) {
    if (!this.recommendationChip) return;
    const level = rec === "danger" || score > 60 ? "danger" : rec === "caution" || score > 30 ? "caution" : "safe";
    const labels = { safe: "Safe", caution: "Caution", danger: "Danger" };
    this.recommendationChip.textContent = labels[level] || "Caution";
    this.recommendationChip.className = `chip chip-recommendation chip-recommendation--${level}`;
    this.recommendationChip.classList.remove("hidden");
  }

  reset() {
    this.peakScore = 0;
    this.fill.style.width = "0%";
    this.fill.className = "meter-fill risk-green";
    this.scoreLabel.innerHTML = `0 <span class="risk-score-denom">/ 100</span>`;
    if (this.meterTrack) this.meterTrack.setAttribute("aria-valuenow", "0");
    this.badges.innerHTML = "";
    if (this.signalsEmpty) this.signalsEmpty.classList.remove("hidden");
    this.explanation.textContent = "Listening for scam patterns…";
    this.banner.classList.add("hidden");
    document.body.classList.remove("has-scam-banner");
    if (this.recommendationChip) {
      this.recommendationChip.className = "chip chip-recommendation chip-recommendation--safe hidden";
    }
  }
}

function colorClass(score) {
  if (score <= 30) return "risk-green";
  if (score <= 60) return "risk-yellow";
  return "risk-red";
}
