// CallRoom — PeerJS signaling + 2-way audio call.
//
// Roles:
//   host  (Person A) — creates the room, registers on PeerJS with a
//                      deterministic peer ID derived from the room ID, and
//                      sees the AI risk panel.
//   guest (Person B) — opens the shared ?room= link and dials the host.
//                      Sees a plain call UI only.
//
// Uses PeerJS's free public cloud signaling server — fine for a local demo,
// not production NAT traversal.

const PEER_ID_PREFIX = "dascamshield-";

export class CallRoom {
  /**
   * @param {object} opts
   * @param {"host"|"guest"} opts.role
   * @param {string} opts.roomId
   * @param {(status: string, level: "ok"|"warn"|"err") => void} opts.onStatus
   * @param {(remoteStream: MediaStream) => void} opts.onRemoteStream
   * @param {() => void} opts.onCallEnded
   */
  constructor({ role, roomId, onStatus, onRemoteStream, onCallEnded }) {
    this.role = role;
    this.roomId = roomId;
    this.onStatus = onStatus;
    this.onRemoteStream = onRemoteStream;
    this.onCallEnded = onCallEnded;

    this.peer = null;
    this.call = null;
    this.localStream = null;
    this.remoteStream = null;
    this.muted = false;
  }

  hostPeerId() {
    return PEER_ID_PREFIX + this.roomId;
  }

  async start() {
    this.localStream = await this._getMic();

    this.onStatus("Connecting to signaling server…", "warn");
    const peerId = this.role === "host" ? this.hostPeerId() : undefined;
    this.peer = new Peer(peerId, { debug: 1 });

    this.peer.on("error", (err) => {
      console.error("[CallRoom] peer error:", err);
      if (err.type === "unavailable-id") {
        this.onStatus("Room ID already in use — reload to create a new room.", "err");
      } else if (err.type === "peer-unavailable") {
        this.onStatus("Host not found — check the room link.", "err");
      } else {
        this.onStatus(`Connection error: ${err.type || err.message}`, "err");
      }
    });

    this.peer.on("disconnected", () => {
      // Try to recover the signaling connection (media keeps flowing P2P).
      this.peer?.reconnect();
    });

    await new Promise((resolve) => this.peer.on("open", resolve));

    if (this.role === "host") {
      this.onStatus("Waiting for the other person to join…", "warn");
      this.peer.on("call", (incoming) => {
        incoming.answer(this.localStream);
        this._attachCall(incoming);
      });
    } else {
      this.onStatus("Calling host…", "warn");
      const outgoing = this.peer.call(this.hostPeerId(), this.localStream);
      this._attachCall(outgoing);
    }
  }

  async _getMic() {
    this.onStatus("Requesting microphone…", "warn");

    // Browsers only expose mediaDevices in a secure context (HTTPS or localhost).
    // Opening via http://192.168.x.x makes navigator.mediaDevices undefined.
    if (!window.isSecureContext) {
      const err = new Error(
        "Microphone needs HTTPS or localhost. Open https://redflag-ai-llal.onrender.com/app or http://127.0.0.1:8000/app — not a LAN http:// IP."
      );
      err.name = "InsecureContextError";
      throw err;
    }

    const devices = navigator.mediaDevices;
    if (!devices || typeof devices.getUserMedia !== "function") {
      const err = new Error(
        "This browser blocked microphone access (no mediaDevices). Use Chrome/Edge/Safari on HTTPS or localhost."
      );
      err.name = "MediaDevicesUnavailable";
      throw err;
    }

    return devices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
      video: false,
    });
  }

  _attachCall(call) {
    this.call = call;
    call.on("stream", (remoteStream) => {
      this.remoteStream = remoteStream;
      this.onStatus("Connected — call in progress", "ok");
      this.onRemoteStream(remoteStream);
    });
    call.on("close", () => {
      this.onStatus("Call ended", "err");
      this.onCallEnded();
    });
    call.on("error", (err) => {
      console.error("[CallRoom] call error:", err);
      this.onStatus("Call error — see console", "err");
    });
  }

  toggleMute() {
    this.muted = !this.muted;
    this.localStream?.getAudioTracks().forEach((t) => (t.enabled = !this.muted));
    return this.muted;
  }

  hangUp() {
    this.call?.close();
    this.localStream?.getTracks().forEach((t) => t.stop());
    this.peer?.destroy();
    this.onCallEnded();
  }
}

export function generateRoomId() {
  const chars = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"; // no confusable 0/O/1/I/L
  return Array.from(crypto.getRandomValues(new Uint8Array(6)))
    .map((b) => chars[b % chars.length])
    .join("");
}
