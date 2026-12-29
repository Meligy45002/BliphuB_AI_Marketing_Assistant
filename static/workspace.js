/* AI workspace: chat, design, video, council, ads. */

const ws = {
  threads: [],
  activeId: "",
  messages: [],
  mode: "auto",
  attachments: [],
  aspects: {},
  models: [],
  busy: false,
};

function wsEl(id) { return document.getElementById(id); }

function setBusy(busy, note) {
  ws.busy = busy;
  const send = wsEl("ws-send");
  send.disabled = busy;
  send.textContent = busy ? "Working…" : "Send ↵";
  if (!busy) removeTyping();
  else showTyping(note);
}

function scrollToEnd() {
  const box = wsEl("ai-messages");
  box.scrollTop = box.scrollHeight;
}

function showTyping(note) {
  removeTyping();
  const bubble = h("div", { class: "ai-bubble", id: "ws-typing" },
    h("div", { class: "typing" }, h("span"), h("span"), h("span")),
    note ? h("div", { class: "typing-note", id: "ws-typing-note" }, note) : null);
  const msg = h("div", { class: "ai-msg" },
    h("div", { class: "ai-avatar" }, "✦"), bubble);
  wsEl("ai-messages").appendChild(msg);
  scrollToEnd();
}

function updateTypingNote(note) {
  const el = wsEl("ws-typing-note");
  if (el) el.textContent = note;
}

function removeTyping() {
  const el = wsEl("ws-typing");
  if (el) el.parentElement.remove();
}

function renderThreads() {
  const box = wsEl("ai-threads");
  box.textContent = "";
  if (!ws.threads.length) {
    box.appendChild(h("p", { class: "muted pad" }, "No conversations yet."));
    return;
  }
  for (const t of ws.threads) {
    const btn = h("button", {
      class: "thread-item" + (t.id === ws.activeId ? " active" : ""),
      type: "button",
      onClick: () => openThread(t.id),
    },
      h("strong", {}, t.title || "New chat"),
      h("small", {}, timeAgo(t.updated || t.created)));
    box.appendChild(btn);
  }
}

function filePreview(asset) {
  if (asset.kind === "image") {
    return h("img", { src: asset.url, alt: asset.name, loading: "lazy" });
  }
  if (asset.kind === "video" || asset.kind === "animation") {
    return h("video", { src: asset.url, controls: true, playsinline: true, preload: "metadata" });
  }
  return h("a", { class: "btn btn-ghost btn-sm", href: asset.url, target: "_blank", rel: "noopener" }, asset.name);
}

function renderMessage(m) {
  const mine = m.role === "user";
  const bubble = h("div", { class: "ai-bubble" });
  const text = String(m.content || "");
  if (mine) {
    bubble.appendChild(h("div", { dir: "auto", style: "white-space:pre-wrap" }, text));
  } else {
    renderRich(bubble, text);
  }
  const files = (m.attachments || []);
  if (files.length) {
    const row = h("div", { class: "ai-files" });
    files.forEach((f) => row.appendChild(filePreview(f)));
    bubble.appendChild(row);
  }
  const metaBits = [];
  if (m.provider) metaBits.push(m.provider);
  if (m.model) metaBits.push(m.model);
  if (m.task) metaBits.push(m.task);
  if (metaBits.length) bubble.appendChild(h("div", { class: "ai-meta" }, metaBits.join(" · ")));
  return h("div", { class: "ai-msg" + (mine ? " user" : "") },
    h("div", { class: "ai-avatar" }, mine ? initials((window.HUB_USER || "You")) : "✦"),
    bubble);
}

function renderMessages() {
  const box = wsEl("ai-messages");
  box.textContent = "";
  if (!ws.messages.length) {
    box.appendChild(buildEmpty());
    bindStarters();
    return;
  }
  for (const m of ws.messages) box.appendChild(renderMessage(m));
  scrollToEnd();
}

function buildEmpty() {
  const empty = h("div", { class: "ws-empty" },
    h("div", { class: "ws-hero" }, "✦"),
    h("h2", {}, "What should we make today?"),
    h("p", { class: "muted" },
      "Strategy, copy, analysis, a design, or a full promo video. BliphuB AI routes it to the best model you have connected — free models first."));
  const grid = h("div", { class: "starter-grid" });
  const starters = [
    ["▧ Design", "/design a bold poster for a 20% coffee discount, warm colours"],
    ["▶ Video", "/video a 15-second promo for our weekend offer, upbeat"],
    ["✦ Council", "/best write a 30-day content plan for an Egyptian coffee brand"],
  ];
  if (window.HUB_IS_MANAGER) starters.push(["▤ Meta Ads", "/ads why is my cost per result increasing this week?"]);
  for (const [title, prompt] of starters) {
    grid.appendChild(h("button", { class: "starter", type: "button", "data-prompt": prompt },
      h("strong", {}, title), h("span", {}, prompt.replace(/^\/\w+\s*/, "").slice(0, 60))));
  }
  empty.appendChild(grid);
  return empty;
}

function bindStarters() {
  document.querySelectorAll(".starter").forEach((btn) => {
    if (btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", () => {
      wsEl("ws-input").value = btn.dataset.prompt || "";
      wsEl("ws-input").focus();
      autoGrow(wsEl("ws-input"));
    });
  });
}

async function openThread(id, force) {
  if (ws.busy && !force) { toast("Wait for the current request to finish.", "info"); return; }
  try {
    const data = await hubApi(`/api/ai/threads/${encodeURIComponent(id)}/messages`);
    ws.activeId = id;
    ws.messages = data.messages || [];
    wsEl("ws-empty") && wsEl("ws-empty").remove();
    renderThreads();
    renderMessages();
    history.replaceState(null, "", `/workspace?thread=${encodeURIComponent(id)}`);
  } catch (e) {
    toast(e.message, "error");
  }
}

function startNewChat() {
  if (ws.busy) return;
  ws.activeId = "";
  ws.messages = [];
  ws.attachments = [];
  renderAttachments();
  renderThreads();
  renderMessages();
  wsEl("ws-input").value = "";
  wsEl("ws-input").focus();
  history.replaceState(null, "", "/workspace");
}

async function loadStatus() {
  try {
    const data = await hubApi("/api/ai/status");
    window.HUB_USER = (data.user && data.user.name) || "";
    ws.aspects = data.aspects || {};
    const ready = data.configured_text || 0;
    wsEl("ai-ready").textContent = ready
      ? `${ready} text model${ready === 1 ? "" : "s"} · ${data.configured_image} image`
      : "No AI models connected yet";
    wsEl("ai-ready").classList.toggle("pill-live", ready > 0);

    const side = wsEl("ws-status");
    side.textContent = "";
    side.appendChild(h("div", {}, `Text models: ${ready}`));
    side.appendChild(h("div", {}, `Image models: ${data.configured_image}`));
    side.appendChild(h("div", {}, `Video: ${data.video && data.video.mp4 ? "MP4 + voiceover" : "WebP fallback"}`));
    side.appendChild(h("div", {}, `Meta Ads: ${data.meta ? "connected" : "not connected"}`));

    const select = wsEl("ws-model");
    select.textContent = "";
    select.appendChild(h("option", { value: "" }, "Best model (auto)"));
    const groups = [
      ["Chat & reasoning", (data.providers && data.providers.text) || []],
      ["Image generation", (data.providers && data.providers.image) || []],
    ];
    for (const [label, list] of groups) {
      const usable = (list || []).filter((p) => p.configured);
      if (!usable.length) continue;
      const og = h("optgroup", { label });
      for (const p of usable) {
        og.appendChild(h("option", { value: p.id },
          `${p.label}${p.free ? " · free" : ""}${p.model ? ` (${p.model})` : ""}`));
      }
      select.appendChild(og);
    }

    ws.threads = data.threads || [];
    renderThreads();
    const params = new URLSearchParams(location.search);
    const threadId = params.get("thread");
    if (threadId) await openThread(threadId);
    const prompt = params.get("prompt");
    if (prompt) {
      wsEl("ws-input").value = prompt;
      autoGrow(wsEl("ws-input"));
      wsEl("ws-input").focus();
    }
  } catch (e) {
    toast("Could not load AI status: " + e.message, "error");
  }
}

/* ------------------------------------------------------------ attachments */
function renderAttachments() {
  const bar = wsEl("attach-bar");
  bar.textContent = "";
  bar.classList.toggle("hidden", ws.attachments.length === 0);
  ws.attachments.forEach((f) => {
    const chip = h("span", { class: "attach-chip" },
      f.kind === "image" ? h("img", { src: f.url, alt: f.name }) : null,
      h("span", {}, f.name),
      h("button", {
        type: "button", title: "Remove",
        onClick: () => {
          ws.attachments = ws.attachments.filter((x) => x.id !== f.id);
          renderAttachments();
        },
      }, "×"));
    bar.appendChild(chip);
  });
}

async function uploadFiles(files) {
  if (!files || !files.length) return;
  const bar = wsEl("attach-bar");
  bar.classList.remove("hidden");
  bar.appendChild(h("span", { class: "muted", id: "ws-uploading" }, "Uploading…"));
  try {
    const data = await hubUpload("/api/ai/upload", files);
    ws.attachments = ws.attachments.concat(data.files || []);
    if (data.errors && data.errors.length) toast(data.errors[0], "error");
  } catch (e) {
    toast(e.message, "error");
  } finally {
    const u = wsEl("ws-uploading");
    if (u) u.remove();
    renderAttachments();
  }
}

/* ------------------------------------------------------------------ send */
function routeNote(mode) {
  if (mode === "design") return "Creating your design — this can take up to a minute…";
  if (mode === "video") return "Writing the script, creating scenes and rendering the video. This usually takes 1-3 minutes…";
  if (mode === "council") return "Consulting several AI models and merging the best answer…";
  if (mode === "ads") return "Reading your Meta Ads data and analysing it…";
  return "Thinking…";
}

async function sendMessage() {
  if (ws.busy) return;
  const input = wsEl("ws-input");
  const text = input.value.trim();
  if (!text && !ws.attachments.length) { input.focus(); return; }

  const attachmentIds = ws.attachments.map((f) => f.id);
  const payload = {
    text,
    mode: ws.mode,
    thread_id: ws.activeId || undefined,
    attachments: attachmentIds,
    aspect: wsEl("ws-aspect").value,
    count: Number(wsEl("ws-count").value || 1),
    model: wsEl("ws-model").value || undefined,
  };

  const localAttachments = ws.attachments.slice();
  if (!ws.activeId) wsEl("ai-messages").textContent = "";
  ws.messages.push({ role: "user", content: text || "(attachment)", attachments: localAttachments });
  renderMessages();

  input.value = "";
  autoGrow(input);
  ws.attachments = [];
  renderAttachments();
  setBusy(true, routeNote(ws.mode));

  try {
    const result = await hubApi("/api/ai/chat", hubJson("POST", payload));
    ws.activeId = result.thread.id;
    ws.messages = ws.messages.filter((m) => m !== undefined);
    removeTyping();
    // Reload authoritative history (includes provider + generated files).
    await openThread(result.thread.id, true);
    ws.threads = (await hubApi("/api/ai/threads")).threads || ws.threads;
    renderThreads();
    if (result.meta && result.meta.fallback) {
      toast("Rendered as animated WebP because ffmpeg is not available.", "info");
    }
  } catch (e) {
    removeTyping();
    const msg = h("div", { class: "ai-msg" },
      h("div", { class: "ai-avatar" }, "!"),
      h("div", { class: "ai-bubble" }, h("p", {}, e.message || "Something went wrong.")));
    wsEl("ai-messages").appendChild(msg);
    scrollToEnd();
    toast(e.message || "Request failed", "error");
  } finally {
    setBusy(false);
    wsEl("ws-input").focus();
  }
}

/* ------------------------------------------------------------------ init */
document.addEventListener("DOMContentLoaded", () => {
  window.HUB_IS_MANAGER = document.body.dataset.manager === "1"
    || !!document.querySelector('[data-mode="ads"]');

  const input = wsEl("ws-input");
  input.addEventListener("input", () => autoGrow(input));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  document.querySelectorAll(".mode").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      ws.mode = btn.dataset.mode;
      const count = wsEl("ws-count");
      count.disabled = ws.mode !== "design" && ws.mode !== "auto";
    });
  });

  wsEl("ws-file").addEventListener("change", (e) => {
    uploadFiles(e.target.files);
    e.target.value = "";
  });
  wsEl("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage();
  });
  wsEl("new-chat").addEventListener("click", startNewChat);
  wsEl("new-chat-2").addEventListener("click", startNewChat);

  loadStatus();
  bindStarters();
});
