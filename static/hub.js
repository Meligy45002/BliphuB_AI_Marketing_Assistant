/* Shared hub helpers: CSRF-aware API, badges, status, formatting. */

const HUB_CSRF = (document.querySelector('meta[name="csrf"]') || {}).content || "";

function hubJson(method, body) {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  };
}

async function hubApi(url, opts = {}) {
  const options = Object.assign({}, opts);
  options.headers = Object.assign({}, options.headers || {});
  const method = (options.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") options.headers["X-CSRF"] = HUB_CSRF;
  return api(url, options);
}

/** Upload several files with progress; resolves parsed JSON with X-CSRF included. */
function hubUpload(url, files, onProgress, field = "files") {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    Array.from(files).forEach((file) => form.append(field, file));
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-CSRF", HUB_CSRF);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error((data && data.error) || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("Network error during upload."));
    xhr.send(form);
  });
}

function timeAgo(iso) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (isNaN(then)) return "";
  const secs = Math.max(1, Math.round((Date.now() - then) / 1000));
  if (secs < 60) return "just now";
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  if (secs < 7 * 86400) return `${Math.floor(secs / 86400)}d ago`;
  return fmtDate(iso);
}

function initials(name) {
  const parts = String(name || "?").trim().split(/\s+/).filter(Boolean);
  return ((parts[0] || "?")[0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}

function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 160) + "px";
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text).then(() => toast("Copied", "success"));
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); toast("Copied", "success"); }
  catch (_) { toast("Copy failed — select it manually", "error"); }
  ta.remove();
  return Promise.resolve();
}

function healthRow(ok, label, detail) {
  return h("li", {},
    h("span", { class: ok ? "ok" : "no" }, ok ? "✓" : "!"),
    h("span", { class: "grow" }, label),
    detail ? h("small", {}, detail) : null);
}

async function refreshHubStatus() {
  try {
    const data = await hubApi("/api/hub/me");
    const s = data.features || {};
    const setDot = (id, on, title) => {
      const dot = $("#" + id);
      if (dot) { dot.classList.toggle("on", !!on); dot.title = title + (on ? ": connected" : ": not connected"); }
    };
    setDot("status-ai", s.ai_models > 0, `${s.ai_models} AI model(s)`);
    setDot("status-meta", s.meta, "Meta Ads");
    setDot("status-bot", s.telegram, "Telegram");
    const unread = data.unread || {};
    const teamBadge = $("#nav-unread-team");
    if (teamBadge) {
      const total = (unread.messages || 0) + (unread.tasks || 0);
      teamBadge.textContent = total > 99 ? "99+" : String(total);
      teamBadge.classList.toggle("hidden", total === 0);
    }
    return data;
  } catch (_) { return null; }
}

document.addEventListener("DOMContentLoaded", () => {
  refreshHubStatus();
  window.setInterval(refreshHubStatus, 45000);
});
