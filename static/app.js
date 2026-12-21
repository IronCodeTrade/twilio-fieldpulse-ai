let dashWs = null;
let callWs = null;
let currentCallSid = null;
let currentStreamBuffer = "";
let wireFrames = [];

const $ = (id) => document.getElementById(id);

function wsProto() {
  return window.location.protocol === "https:" ? "wss" : "ws";
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

async function fetchState() {
  const res = await fetch("/api/dashboard/state");
  const data = await res.json();
  renderState(data);
}

function renderState(state) {
  if (state.config) {
    const mode = state.config.twilio_configured ? "Twilio Live" : "Sandbox Ready";
    const ai = state.config.ai_mode === "gemini" ? "Gemini Flash" : "Local NLU";
    $("modeBadge").textContent = `${mode} • ${ai} • ${state.config.tts_provider}`;
  }

  const m = state.metrics || {};
  $("kpiActiveCalls").textContent = m.active_calls ?? 0;
  $("kpiOpenOrders").textContent = m.open_work_orders ?? 0;
  $("kpiCritical").textContent = m.critical_p1_orders ?? 0;
  $("kpiBargeIns").textContent = m.barge_ins_handled ?? 0;
  $("kpiTtft").textContent = `${m.avg_ttft_ms ?? 0} ms`;
  $("kpiSms").textContent = m.sms_sent ?? 0;

  // Render transcript
  const tf = $("transcriptFeed");
  if (state.transcripts && state.transcripts.length > 0) {
    tf.innerHTML = state.transcripts.map((t) => {
      const cls = t.interrupted ? "turn assistant interrupted" : `turn ${t.role}`;
      const roleLabel = t.role === "caller" ? "Caller" : "FieldPulse AI";
      const ttft = t.ttft_ms ? `TTFT ${t.ttft_ms} ms` : "";
      const intTag = t.interrupted ? `<span class="tag-interrupt">⚡ BARGE-IN INTERRUPTED</span>` : "";
      const partial = t.utterance_until_interrupt
        ? `<div class="muted-small" style="margin-top:4px;">Spoken before interrupt: "${escapeHtml(t.utterance_until_interrupt)}"</div>`
        : "";
      return `<div class="${cls}">
        <div class="turn-meta"><strong>${roleLabel}</strong><span>${intTag} ${ttft}</span></div>
        <div>${escapeHtml(t.text)}</div>
        ${partial}
      </div>`;
    }).join("");
    tf.scrollTop = tf.scrollHeight;
  } else {
    tf.innerHTML = '<div class="empty-state">Click <strong>Run Live Barge-In Call Demo</strong> or <strong>Start WS Call</strong> to stream a live ConversationRelay session.</div>';
  }

  // Render work orders
  const wol = $("workOrdersList");
  if (state.work_orders && state.work_orders.length > 0) {
    wol.innerHTML = state.work_orders.map((w) => {
      const isP1 = w.severity === "P1-CRITICAL";
      return `<div class="wo-card ${isP1 ? "p1" : ""}">
        <div class="wo-top">
          <span class="wo-id">${escapeHtml(w.ticket_id)} • ${escapeHtml(w.category.toUpperCase())}</span>
          <span class="sev-pill ${isP1 ? "sev-p1" : "sev-p2"}">${escapeHtml(w.severity)} • ${escapeHtml(w.status)}</span>
        </div>
        <div class="wo-meta">
          <strong>Location:</strong> ${escapeHtml(w.address)} (Unit ${escapeHtml(w.unit || "Main")})<br/>
          <strong>Assigned Tech:</strong> ${escapeHtml(w.technician_name)} • <strong>ETA:</strong> ${w.eta_minutes} min
        </div>
        <div class="wo-safety">🛡️ ${escapeHtml(w.safety_protocol)}</div>
      </div>`;
    }).join("");
  } else {
    wol.innerHTML = '<div class="empty-state">No work orders yet. When a caller reports an emergency, FieldPulse AI triages severity, assigns the nearest certified technician, and dispatches in real time.</div>';
  }

  // Render technicians
  const tg = $("techGrid");
  if (state.technicians) {
    tg.innerHTML = state.technicians.map((tech) => {
      const busy = tech.status !== "available";
      return `<div class="tech-card ${busy ? "dispatched" : ""}">
        <div class="tech-name">
          <span>${escapeHtml(tech.name)}</span>
          <span class="${busy ? "dot-busy" : "dot-avail"}">${busy ? "● DISPATCHED" : "● READY"}</span>
        </div>
        <div class="muted-small">${escapeHtml(tech.specialty.toUpperCase())} • ETA ${tech.eta_minutes}m • ${escapeHtml(tech.zone)}</div>
      </div>`;
    }).join("");
  }

  // Render tools
  const toolFeed = $("toolFeed");
  if (state.tool_events && state.tool_events.length > 0) {
    toolFeed.innerHTML = state.tool_events.map((ev) => `<div class="tool-item">
      <div class="tool-head"><span>${escapeHtml(ev.tool_name)}()</span><span>${ev.latency_ms} ms</span></div>
      <div class="tool-body">${escapeHtml(ev.result_json)}</div>
    </div>`).join("");
  } else {
    toolFeed.innerHTML = '<div class="empty-state">Autonomous tool calls appear here with execution latency.</div>';
  }

  // Render SMS
  const smsFeed = $("smsFeed");
  if (state.sms_messages && state.sms_messages.length > 0) {
    smsFeed.innerHTML = state.sms_messages.map((s) => `<div class="sms-item ${s.direction}">
      <div class="turn-meta">
        <strong>${s.direction === "outbound" ? "OUTBOUND SMS" : "INBOUND SMS"} (${escapeHtml(s.delivery_mode)})</strong>
        <span>${escapeHtml(s.ticket_id || "")}</span>
      </div>
      <div>${escapeHtml(s.body)}</div>
    </div>`).join("");
  } else {
    smsFeed.innerHTML = '<div class="empty-state">Twilio SMS confirmations and two-way webhook replies appear here.</div>';
  }
}

function appendWire(dir, obj) {
  wireFrames.unshift({ dir, obj, ts: new Date().toLocaleTimeString() });
  wireFrames = wireFrames.slice(0, 30);
  $("wireFeed").innerHTML = wireFrames.map((w) =>
    `<div><span style="color:${w.dir === "in" ? "#38bdf8" : "#10b981"}">[${w.ts} ${w.dir.toUpperCase()}]</span> ${escapeHtml(JSON.stringify(w.obj))}</div>`
  ).join("");
}

function connectDashboardWs() {
  dashWs = new WebSocket(`${wsProto()}://${window.location.host}/ws/dashboard`);
  dashWs.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.event === "snapshot") {
      renderState(msg.data);
    } else if (msg.event === "wire_frame") {
      appendWire(msg.data.direction, msg.data.frame);
    } else {
      fetchState();
    }
  };
  dashWs.onclose = () => setTimeout(connectDashboardWs, 1500);
}

function startCallWs() {
  return new Promise((resolve) => {
    if (callWs && callWs.readyState === WebSocket.OPEN) {
      resolve();
      return;
    }
    currentCallSid = "CA" + Math.random().toString(16).slice(2, 18);
    callWs = new WebSocket(`${wsProto()}://${window.location.host}/ws/conversation-relay`);
    callWs.onopen = () => {
      const setupFrame = {
        type: "setup",
        sessionId: "VX" + Math.random().toString(16).slice(2, 14),
        callSid: currentCallSid,
        from: "+15550192027",
        to: "+15550199000",
        direction: "inbound",
      };
      callWs.send(JSON.stringify(setupFrame));
      $("callStatusPill").className = "pill-live";
      $("callStatusPill").textContent = `Live • ${currentCallSid.slice(0, 10)}`;
      $("btnInterrupt").disabled = false;
      $("btnDtmf0").disabled = false;
      $("btnEndCall").disabled = false;
      resolve();
    };
    callWs.onmessage = (ev) => {
      const frame = JSON.parse(ev.data);
      if (frame.type === "text") {
        $("streamingBanner").classList.remove("hidden");
        currentStreamBuffer += frame.token || "";
        $("streamingText").textContent = "Agent speaking: " + currentStreamBuffer.slice(-110);
        if (frame.last) {
          appendWire("out", { type: "text", token: currentStreamBuffer.slice(0, 80) + "…", last: true });
          setTimeout(() => $("streamingBanner").classList.add("hidden"), 450);
          currentStreamBuffer = "";
        }
      }
    };
    callWs.onclose = () => {
      $("callStatusPill").className = "pill-muted";
      $("callStatusPill").textContent = "Call Ended";
      $("btnInterrupt").disabled = true;
      $("btnDtmf0").disabled = true;
      $("btnEndCall").disabled = true;
      $("streamingBanner").classList.add("hidden");
    };
  });
}

async function sendCallerPrompt(text, tokenDelaySec = 0.025) {
  await startCallWs();
  currentStreamBuffer = "";
  const frame = { type: "prompt", voicePrompt: text, lang: "en-US", last: true, tokenDelaySec };
  callWs.send(JSON.stringify(frame));
}

function sendBargeIn() {
  if (!callWs || callWs.readyState !== WebSocket.OPEN) return;
  const partial = currentStreamBuffer || "I have logged P1-CRITICAL ticket and dispatched...";
  callWs.send(JSON.stringify({ type: "interrupt", utteranceUntilInterrupt: partial.trim() }));
  $("streamingBanner").classList.add("hidden");
  currentStreamBuffer = "";
}

async function runGuidedDemo() {
  $("btnRunDemo").disabled = true;
  await fetch("/api/demo/reset", { method: "POST" });
  wireFrames = [];
  await startCallWs();
  await new Promise((r) => setTimeout(r, 350));

  // Turn 1: Initial emergency call
  await sendCallerPrompt("Emergency! A main water pipe just burst in the hallway at 742 Evergreen Avenue Unit 4A!", 0.035);
  await new Promise((r) => setTimeout(r, 1100));

  // Live Barge-In Interrupt mid-response!
  sendBargeIn();
  await new Promise((r) => setTimeout(r, 400));

  // Turn 2: Caller corrects unit & escalates electrical hazard
  await sendCallerPrompt("Wait sorry, it is actually Unit 4B, and water is pouring right onto the electrical panel!", 0.015);
  await new Promise((r) => setTimeout(r, 1600));

  // Turn 3: Caller confirms safety
  await sendCallerPrompt("Thank you, we stepped away from the panel. That's all for now.", 0.01);
  await new Promise((r) => setTimeout(r, 1200));

  $("btnRunDemo").disabled = false;
}

async function simulateInboundSms(body) {
  const form = new URLSearchParams({
    From: "+15550192027",
    To: "+15550199000",
    Body: body,
    MessageSid: "SM" + Math.random().toString(16).slice(2, 18),
  });
  await fetch("/twiml/sms", { method: "POST", body: form });
  await fetchState();
}

// Event bindings
$("btnConnectCall").onclick = () => startCallWs();
$("btnInterrupt").onclick = () => sendBargeIn();
$("btnDtmf0").onclick = () => {
  if (callWs && callWs.readyState === WebSocket.OPEN) {
    callWs.send(JSON.stringify({ type: "dtmf", digit: "0" }));
  }
};
$("btnEndCall").onclick = () => {
  if (callWs) callWs.close();
};
$("btnSendPrompt").onclick = () => {
  const val = $("callerInput").value.trim();
  if (!val) return;
  $("callerInput").value = "";
  sendCallerPrompt(val, 0.015);
};
$("callerInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("btnSendPrompt").click();
});
$("btnRunDemo").onclick = () => runGuidedDemo();
$("btnReset").onclick = async () => {
  if (callWs) callWs.close();
  wireFrames = [];
  await fetch("/api/demo/reset", { method: "POST" });
  await fetchState();
};
$("btnSmsStatus").onclick = () => simulateInboundSms("STATUS");
$("btnSmsArrived").onclick = () => simulateInboundSms("ARRIVED");
$("btnOutbound").onclick = async () => {
  const to_number = $("outboundPhone").value.trim();
  const res = await fetch("/api/calls/outbound", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ to_number }),
  });
  const data = await res.json();
  $("outboundResult").textContent = res.ok
    ? `Triggered ${data.mode} call ${data.call_sid} (${data.status})`
    : `Error: ${data.detail}`;
  await fetchState();
};

document.querySelectorAll(".tab").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
    btn.classList.add("active");
    $("tab-" + btn.dataset.tab).classList.add("active");
  };
});

connectDashboardWs();
fetchState();
