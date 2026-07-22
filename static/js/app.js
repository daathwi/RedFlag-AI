// App entry — platform layout: call pane (70%) + AI fraud analyst chat (30%, host only).

import { CallRoom, generateRoomId } from "./callRoom.js";
import { AudioTapService } from "./audioTap.js";
import { GeminiLiveClient } from "./geminiLiveClient.js";
import { AiChatPanel } from "./aiChatPanel.js";
import { DemoMode } from "./demoMode.js";
import { SpeechCapture } from "./speechCapture.js";

const $ = (id) => document.getElementById(id);

const landingView = $("landing-view");
const callView = $("call-view");
const aiPane = $("ai-pane");
const remoteAudio = $("remote-audio");
const callStage = $("call-stage");

const params = new URLSearchParams(location.search);
const roomFromUrl = (params.get("room") || "").toUpperCase();

let callRoom = null;
let gemini = null;
let audioTap = null;
let demoMode = null;
let aiChat = null;
let speechCapture = null;
let role = null;

function setCallStatus(message, level) {
  const headline = $("conn-status");
  if (headline) {
    headline.textContent =
      level === "ok" ? "On call" : level === "err" && message === "Call ended" ? "Call ended" : message;
  }
  const hint = $("call-status-hint");
  if (hint) {
    hint.textContent =
      level === "ok" ? "Connected · encrypted room" : level === "warn" ? message : level === "err" ? message : message;
  }
  $("status-dot").className = `status-dot ${level || ""}`;
  callStage?.classList.toggle("call-stage--live", level === "ok");
}

function setRoleBadges(asRole) {
  const chip = $("role-chip");
  const protectedChip = $("role-protected");
  const workspace = $("workspace");
  const demoWrap = $("demo-toggle-wrap");

  if (asRole === "host") {
    chip.textContent = "Host";
    chip.className = "pill pill-role pill-role--host";
    chip.classList.remove("hidden");
    protectedChip.classList.remove("hidden");
    workspace?.classList.add("platform--host");
    workspace?.classList.remove("platform--guest");
    demoWrap?.classList.remove("hidden");
    $("role-badges")?.classList.remove("hidden");
  } else {
    chip.textContent = "Guest";
    chip.className = "pill pill-role";
    chip.classList.remove("hidden");
    protectedChip.classList.add("hidden");
    workspace?.classList.add("platform--guest");
    workspace?.classList.remove("platform--host");
    demoWrap?.classList.add("hidden");
    $("role-badges")?.classList.remove("hidden");
  }
  workspace?.classList.remove("workspace--loading");
}

async function enterCall(asRole, roomId) {
  role = asRole;
  landingView.classList.add("hidden");
  callView.classList.remove("hidden");
  $("role-badges")?.classList.remove("hidden");

  $("room-id").textContent = roomId;
  $("share-link").value = `${location.origin}${location.pathname}?room=${roomId}`;
  setRoleBadges(role);

  if (role === "host") {
    aiPane.classList.remove("hidden");
    initShield();
  }

  callRoom = new CallRoom({
    role,
    roomId,
    onStatus: setCallStatus,
    onRemoteStream: (remoteStream) => {
      remoteAudio.srcObject = remoteStream;
      if (role === "host") onRemoteStreamForShield(remoteStream);
    },
    onCallEnded: () => {
      setCallStatus("Call ended", "err");
      teardownShield();
    },
  });

  try {
    await callRoom.start();
    // Host: start AI audio tap on the local mic immediately so talking is
    // analyzed even before the guest joins; remote stream is added later.
    if (role === "host") startLiveTap();
  } catch (err) {
    console.error(err);
    const msg =
      err.name === "NotAllowedError" || err.name === "NotFoundError"
        ? "Microphone permission denied — allow mic access and reload."
        : err.name === "InsecureContextError" || err.name === "MediaDevicesUnavailable"
          ? err.message
          : `Could not start call: ${err.message}`;
    setCallStatus(msg, "err");
  }
}

function initShield() {
  aiChat = new AiChatPanel();
  aiChat.reset();

  gemini = new GeminiLiveClient({
    onRisk: (risk) => aiChat.addVerdict(risk),
    onStatus: (msg, level) => aiChat.setAiStatus(msg, level),
    onTranscript: (text, isFinal) => aiChat.updateLiveTranscript(text, isFinal),
  });
  gemini.connect();

  audioTap = new AudioTapService((pcm16) => gemini.sendAudioChunk(pcm16));

  speechCapture = new SpeechCapture((text) => {
    aiChat.addSpeechBubble("you", text);
    gemini.sendText(`[Host on call said]: ${text}`);
  });

  demoMode = new DemoMode({
    gemini,
    audioTap,
    onLine: (line) => {
      aiChat.addSpeechBubble("caller", line);
    },
    onRisk: (risk) => aiChat.addVerdict(risk),
  });

  $("demo-toggle").addEventListener("change", (e) => {
    if (e.target.checked) startDemo();
    else stopDemo();
  });
}

function startLiveTap() {
  if (!audioTap || $("demo-toggle")?.checked) return;
  audioTap.start();
  if (callRoom?.localStream) audioTap.addStream(callRoom.localStream);
  if (callRoom?.remoteStream) audioTap.addStream(callRoom.remoteStream);
  speechCapture?.start();
  aiChat?.setAiStatus("Listening to your call", "ok");
}

function onRemoteStreamForShield() {
  // Guest joined — make sure remote audio is tapped (local already is).
  if (!audioTap || $("demo-toggle")?.checked) return;
  if (callRoom?.remoteStream) audioTap.addStream(callRoom.remoteStream);
  aiChat?.setAiStatus("Listening to your call", "ok");
}

function startDemo() {
  speechCapture?.stop();
  audioTap.stop();
  aiChat.reset();
  aiChat.setAiStatus("Demo — scripted scam call", "warn");
  demoMode.start().catch((err) => {
    console.error("[Demo] failed:", err);
    aiChat.setAiStatus("Demo failed — see console", "err");
  });
}

function stopDemo() {
  demoMode.stop();
  audioTap.stop();
  aiChat.setAiStatus("Paused", "warn");
  if (callRoom?.remoteStream) startLiveTap();
}

function teardownShield() {
  demoMode?.stop();
  speechCapture?.stop();
  audioTap?.stop();
  gemini?.close();
}

$("start-call-btn").addEventListener("click", () => {
  const roomId = generateRoomId();
  history.replaceState(null, "", `?room=${roomId}&host=1`);
  enterCall("host", roomId);
});

$("copy-link-btn").addEventListener("click", async () => {
  await navigator.clipboard.writeText($("share-link").value);
  $("copy-link-btn").textContent = "Copied!";
  setTimeout(() => ($("copy-link-btn").textContent = "Copy"), 1500);
});

$("mute-btn").addEventListener("click", () => {
  const muted = callRoom?.toggleMute();
  const btn = $("mute-btn");
  btn.classList.toggle("is-muted", muted);
  btn.querySelector(".btn-label").textContent = muted ? "Unmute" : "Mute";
});

$("hangup-btn").addEventListener("click", () => {
  callRoom?.hangUp();
  $("hangup-btn").disabled = true;
});

if (roomFromUrl) {
  enterCall(params.get("host") === "1" ? "host" : "guest", roomFromUrl);
}
