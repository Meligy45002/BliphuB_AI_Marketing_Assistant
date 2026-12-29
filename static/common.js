/* Shared helpers for the client portal and the team console. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/** Tiny safe DOM builder: h("div", {class: "x", onClick: fn}, "text", child) */
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "value") el.value = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  const add = (kid) => {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) return kid.forEach(add);
    el.appendChild(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  };
  kids.forEach(add);
  return el;
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* not JSON */ }
  if (!res.ok) {
    const err = new Error((data && data.error) || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

const jsonBody = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** Upload one file with progress. Resolves with parsed JSON, rejects with Error. */
function uploadFile(url, file, onProgress, extra = {}, field = "files") {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append(field, file);
    Object.entries(extra).forEach(([k, v]) => form.append(k, v));
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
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

function fmtSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB`;
}

function fmtDate(iso, withTime = false) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return d.toLocaleString(undefined, withTime
    ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }
    : { day: "numeric", month: "short", year: "numeric" });
}

function toast(message, type = "info") {
  let box = $("#toasts");
  if (!box) { box = h("div", { id: "toasts", class: "toasts" }); document.body.appendChild(box); }
  const t = h("div", { class: `toast ${type}` }, message);
  box.appendChild(t);
  setTimeout(() => t.classList.add("out"), 3800);
  setTimeout(() => t.remove(), 4200);
}

/* ---------- lightbox ---------- */
function openLightbox({ url, kind, name }) {
  closeLightbox();
  const media = kind === "video"
    ? h("video", { src: url, controls: true, autoplay: true, playsinline: true })
    : h("img", { src: url, alt: name || "" });
  const box = h("div", { class: "lightbox", id: "lightbox", onClick: (e) => { if (e.target === box) closeLightbox(); } },
    h("button", { class: "lightbox-close", "aria-label": "Close", onClick: closeLightbox }, "×"),
    h("div", { class: "lightbox-body" }, media, h("div", { class: "lightbox-caption" }, name || "")),
  );
  document.body.appendChild(box);
}
function closeLightbox() {
  const box = $("#lightbox");
  if (box) { const v = $("video", box); if (v) v.pause(); box.remove(); }
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeLightbox(); });

/** Clickable thumbnail for an image or video. `url` is the file URL. */
function mediaThumb(asset, url) {
  const inner = asset.kind === "video"
    ? [h("video", { src: `${url}#t=0.5`, preload: "metadata", muted: true, playsinline: true }),
       h("span", { class: "play-badge", "aria-hidden": "true" }, "▶")]
    : [h("img", { src: url, alt: asset.name, loading: "lazy" })];
  return h("button", {
    type: "button", class: `thumb ${asset.kind}`, title: asset.name,
    onClick: () => openLightbox({ url, kind: asset.kind, name: asset.name }),
  }, inner);
}

/* ---------- light rich text (bold + bullets), built with DOM nodes ---------- */
function _inline(parent, text) {
  text.split(/(\*\*[^*]+\*\*)/g).forEach((part) => {
    if (!part) return;
    if (/^\*\*[^*]+\*\*$/.test(part)) parent.appendChild(h("strong", {}, part.slice(2, -2)));
    else parent.appendChild(document.createTextNode(part));
  });
}

function renderRich(el, text) {
  el.textContent = "";
  let list = null;
  for (const raw of String(text || "").split(/\r?\n/)) {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    if (bullet) {
      if (!list) { list = h("ul"); el.appendChild(list); }
      const li = h("li", { dir: "auto" });
      _inline(li, bullet[1]);
      list.appendChild(li);
      continue;
    }
    list = null;
    if (!line.trim()) continue;
    const p = h("p", { dir: "auto" });
    _inline(p, line);
    el.appendChild(p);
  }
}

const STATUS_LABELS = {
  draft: "Draft", submitted: "Submitted", in_progress: "In progress", delivered: "Delivered",
  requested: "Requested", completed: "Completed",
};
function statusPill(status) {
  return h("span", { class: `pill pill-${status}` }, STATUS_LABELS[status] || status);
}
