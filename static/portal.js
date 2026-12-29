/* BliphuB client portal */
(() => {
  const LS_KEY = "bliphub_project_id";
  const state = {
    config: null,
    project: null,
    pending: [],        // files attached to the next chat message
    revPending: [],     // references attached to the next update request
    sending: false,
    typing: false,
    tab: "chat",
  };

  const el = {
    messages: $("#messages"), chips: $("#chips"), pending: $("#pending"),
    form: $("#chat-form"), input: $("#question-input"), send: $("#send-btn"),
    attach: $("#attach-btn"), fileInput: $("#file-input"), filesTabInput: $("#files-tab-input"),
    chatWrap: $("#chat-wrap"), submit: $("#submit-btn"),
    briefForm: $("#brief-form"), saveState: $("#save-state"),
    dropzone: $("#dropzone"), fileGrid: $("#file-grid"),
    updForm: $("#update-form"), updRelated: $("#upd-related"), updText: $("#upd-text"),
    updAttach: $("#upd-attach"), updInput: $("#upd-file-input"), updPending: $("#upd-pending"),
    updSubmit: $("#upd-submit"), revList: $("#rev-list"), delivList: $("#deliv-list"),
  };

  const pid = () => state.project.id;
  const mediaUrl = (a) => `/media/${pid()}/${a.file}`;
  const delivUrl = (d, dl = false) => `/deliverables/${pid()}/${d.file}${dl ? "?download=1" : ""}`;

  /* ------------------------------------------------------------ init */
  async function init() {
    state.config = await api("/api/config");
    const urlId = new URLSearchParams(location.search).get("p");
    let project = null;
    for (const id of [urlId, localStorage.getItem(LS_KEY)]) {
      if (!id || project) continue;
      try { project = await api(`/api/projects/${id}`); } catch (_) { /* try next */ }
    }
    if (!project) project = (await api("/api/projects", { method: "POST" })).project;
    localStorage.setItem(LS_KEY, project.id);
    if (urlId) history.replaceState(null, "", location.pathname);
    state.project = project;

    buildBriefForm();
    bindEvents();
    renderAll(true);
    setInterval(poll, 25000);
  }

  /* ------------------------------------------------------------ render */
  function renderAll(scroll) {
    renderRail();
    renderMessages(scroll);
    renderChips();
    syncBrief();
    renderFiles();
    renderUpdates();
    renderSubmit();
  }

  function briefDone(keys) {
    const b = state.project.brief;
    return keys.every((k) => (b[k] || "").trim());
  }

  function renderRail() {
    const p = state.project;
    $("#rail-title").textContent = p.brief.project_name || "New project";
    $("#rail-ref").textContent = `Ref ${p.ref}`;
    $("#rail-status").replaceChildren(statusPill(p.status));
    const items = [
      ["Contact details", briefDone(["client_name", "email"])],
      ["Project details", briefDone(["project_name", "project_type", "goals", "deadline"])],
      ["Files uploaded", p.assets.length > 0],
      ["Submitted to team", p.status !== "draft"],
    ];
    $("#checklist").replaceChildren(...items.map(([label, done]) =>
      h("li", { class: done ? "done" : "" }, h("span", { class: "dot" }, "✓"), label)));
    $("#count-files").textContent = p.assets.length;
    $("#count-updates").textContent = p.revisions.length;
  }

  function renderSubmit() {
    const submitted = state.project.status !== "draft";
    el.submit.disabled = submitted;
    el.submit.textContent = submitted ? "Submitted ✓" : "Submit to team";
  }

  function messageEl(m, assets) {
    const who = m.role === "user" ? "user" : m.role === "team" ? "team" : "bot";
    const bubble = h("div", { class: "bubble" });
    if (m.content) {
      const t = h("div", { class: "text" });
      renderRich(t, m.content);
      bubble.appendChild(t);
    }
    const atts = (m.attachments || []).map((id) => assets[id]).filter(Boolean);
    if (atts.length) bubble.appendChild(h("div", { class: "att-grid" }, atts.map((a) => mediaThumb(a, mediaUrl(a)))));
    const name = who === "user" ? "You" : who === "team" ? "BliphuB Team" : "BliphuB Assistant";
    return h("div", { class: `message ${who}` },
      who === "user" ? null : h("div", { class: "avatar" }, who === "team" ? "T" : "B"),
      h("div", { class: "msg-body" }, bubble, h("div", { class: "meta" }, `${name} · ${fmtDate(m.ts, true)}`)));
  }

  function renderMessages(scroll) {
    const assets = Object.fromEntries(state.project.assets.map((a) => [a.id, a]));
    const nodes = state.project.messages.map((m) => messageEl(m, assets));
    if (state.typing) {
      nodes.push(h("div", { class: "message bot" }, h("div", { class: "avatar" }, "B"),
        h("div", { class: "msg-body" }, h("div", { class: "bubble" },
          h("span", { class: "typing-dots" }, h("span"), h("span"), h("span"))))));
    }
    const nearBottom = el.messages.scrollHeight - el.messages.scrollTop - el.messages.clientHeight < 120;
    el.messages.replaceChildren(...nodes);
    if (scroll || nearBottom) el.messages.scrollTop = el.messages.scrollHeight;
  }

  function renderChips() {
    const userMsgs = state.project.messages.filter((m) => m.role === "user").length;
    const chips = [];
    if (userMsgs === 0) chips.push(["Describe my project", () => { el.input.value = "I'd like to start a new project. "; el.input.focus(); }]);
    chips.push(["Upload images or videos", () => el.fileInput.click()]);
    chips.push(["Request a design update", () => setTab("updates")]);
    el.chips.replaceChildren(...chips.map(([label, fn]) =>
      h("button", { type: "button", class: "chip", onClick: fn }, label)));
  }

  /* ----- brief form ----- */
  function buildBriefForm() {
    el.briefForm.replaceChildren(...state.config.fields.map((f) => {
      const control = f.multiline
        ? h("textarea", { id: `f-${f.key}`, name: f.key, dir: "auto", placeholder: f.placeholder })
        : h("input", { id: `f-${f.key}`, name: f.key, type: f.key === "email" ? "email" : "text", dir: "auto", placeholder: f.placeholder });
      control.addEventListener("input", scheduleBriefSave);
      const wide = f.multiline || ["project_name", "project_type"].includes(f.key);
      return h("div", { class: `field${wide && f.multiline ? " full" : ""}`, id: `field-${f.key}` },
        h("label", { for: `f-${f.key}` }, f.label, f.required ? h("span", { class: "req" }, "*") : null),
        control);
    }));
  }

  function syncBrief(flashKeys = []) {
    for (const f of state.config.fields) {
      const input = $(`#f-${f.key}`);
      if (!input || document.activeElement === input) continue;
      const val = state.project.brief[f.key] || "";
      if (input.value !== val) input.value = val;
    }
    flashKeys.forEach((k) => {
      const field = $(`#field-${k}`);
      if (!field) return;
      field.classList.remove("flash");
      void field.offsetWidth;
      field.classList.add("flash");
      if (!$(".tag-auto", field)) $("label", field).appendChild(h("span", { class: "tag-auto" }, "added from chat"));
    });
  }

  let saveTimer = null;
  function scheduleBriefSave() {
    el.saveState.textContent = "Saving…";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveBrief, 700);
  }
  async function saveBrief() {
    const data = {};
    state.config.fields.forEach((f) => { data[f.key] = $(`#f-${f.key}`).value; });
    $$(".field.invalid").forEach((n) => n.classList.remove("invalid"));
    try {
      const res = await api(`/api/projects/${pid()}/brief`, jsonBody("PUT", data));
      state.project.brief = res.project.brief;
      state.project.updated = res.project.updated;
      el.saveState.textContent = "All changes saved";
      renderRail();
    } catch (e) {
      el.saveState.textContent = "Could not save";
      toast(e.message, "error");
    }
  }

  /* ----- files ----- */
  function renderFiles() {
    const assets = state.project.assets;
    if (!assets.length) {
      el.fileGrid.replaceChildren(h("div", { class: "empty", style: "grid-column:1/-1" }, "No files yet."));
      return;
    }
    el.fileGrid.replaceChildren(...[...assets].reverse().map((a) =>
      h("div", { class: "file-card" },
        mediaThumb(a, mediaUrl(a)),
        h("div", { class: "file-info" },
          h("span", { class: "file-name", title: a.name }, a.name),
          h("span", { class: "file-sub" }, `${a.kind === "video" ? "Video" : "Image"} · ${fmtSize(a.size)} · ${fmtDate(a.ts)}`)),
        h("div", { class: "file-actions" },
          h("button", { type: "button", class: "btn btn-danger-ghost btn-sm", onClick: () => removeAsset(a) }, "Remove")))));
  }

  async function removeAsset(a) {
    if (!confirm(`Remove "${a.name}"?`)) return;
    try {
      await api(`/api/projects/${pid()}/files/${a.id}`, { method: "DELETE" });
      state.project.assets = state.project.assets.filter((x) => x.id !== a.id);
      state.pending = state.pending.filter((p) => !p.asset || p.asset.id !== a.id);
      renderPending(); renderFiles(); renderRail(); renderUpdates();
    } catch (e) { toast(e.message, "error"); }
  }

  /* ----- uploads ----- */
  function validateFile(file) {
    const ext = "." + (file.name.split(".").pop() || "").toLowerCase();
    const ok = [...state.config.image_ext, ...state.config.video_ext].includes(ext);
    if (!ok) return `"${file.name}" isn't supported. Use images (JPG, PNG, GIF, WebP) or videos (MP4, MOV, WebM).`;
    if (file.size > state.config.max_upload_mb * 1024 * 1024) return `"${file.name}" is larger than ${state.config.max_upload_mb} MB.`;
    return null;
  }

  /** Upload files; each becomes an entry in `list` (state.pending or state.revPending). */
  function startUploads(files, list, rerender, alsoAddToChat) {
    for (const file of files) {
      const err = validateFile(file);
      if (err) { toast(err, "error"); continue; }
      const entry = { key: Math.random().toString(36).slice(2), file, progress: 0, asset: null, error: null };
      list.push(entry);
      rerender();
      uploadFile(`/api/projects/${pid()}/files`, file, (p) => { entry.progress = p; rerender(true); })
        .then((res) => {
          entry.asset = res.saved[0];
          state.project.assets.push(entry.asset);
          renderRail(); renderFiles(); renderUpdates(); rerender();
        })
        .catch((e) => { entry.error = e.message; toast(e.message, "error"); rerender(); });
    }
    if (alsoAddToChat && files.length) toast("Files added. Tell the assistant what they are for, then press Send.", "success");
  }

  function renderPending(progressOnly) {
    if (progressOnly) {
      state.pending.forEach((p) => {
        const bar = $(`[data-key="${p.key}"] .p-bar i`);
        if (bar) bar.style.width = `${Math.round(p.progress * 100)}%`;
      });
      return;
    }
    el.pending.replaceChildren(...state.pending.map((p) => {
      const visual = p.asset
        ? mediaThumb(p.asset, mediaUrl(p.asset))
        : h("div", { class: "p-thumb" }, p.error ? "!" : "↑");
      return h("div", { class: `p-item${p.error ? " error" : ""}`, "data-key": p.key },
        visual,
        h("div", { class: "p-name", title: p.error || p.file.name }, p.error ? "Failed" : p.file.name),
        p.asset ? null : h("div", { class: "p-bar" }, h("i", { style: `width:${Math.round(p.progress * 100)}%` })),
        h("button", { type: "button", class: "p-remove", "aria-label": "Remove", onClick: () => removePending(p) }, "×"));
    }));
  }

  function removePending(p) {
    state.pending = state.pending.filter((x) => x !== p);
    renderPending();
  }

  function renderRevPending(progressOnly) {
    if (progressOnly) {
      state.revPending.forEach((p) => {
        const bar = $(`[data-key="${p.key}"] .p-bar i`);
        if (bar) bar.style.width = `${Math.round(p.progress * 100)}%`;
      });
      return;
    }
    el.updPending.replaceChildren(...state.revPending.map((p) =>
      h("div", { class: `p-item${p.error ? " error" : ""}`, "data-key": p.key },
        p.asset ? mediaThumb(p.asset, mediaUrl(p.asset)) : h("div", { class: "p-thumb" }, p.error ? "!" : "↑"),
        h("div", { class: "p-name", title: p.error || p.file.name }, p.error ? "Failed" : p.file.name),
        p.asset ? null : h("div", { class: "p-bar" }, h("i", { style: `width:${Math.round(p.progress * 100)}%` })),
        h("button", { type: "button", class: "p-remove", "aria-label": "Remove",
          onClick: () => { state.revPending = state.revPending.filter((x) => x !== p); renderRevPending(); } }, "×"))));
  }

  /* ----- design updates ----- */
  function renderUpdates() {
    const p = state.project;
    const keep = el.updRelated.value;
    const opts = [h("option", { value: "" }, "General / not file-specific")];
    p.deliverables.forEach((d) => opts.push(h("option", { value: `deliverable:${d.id}` }, `Delivered v${d.version}: ${d.name}`)));
    p.assets.forEach((a) => opts.push(h("option", { value: `asset:${a.id}` }, `Uploaded: ${a.name}`)));
    el.updRelated.replaceChildren(...opts);
    if ([...el.updRelated.options].some((o) => o.value === keep)) el.updRelated.value = keep;

    const assets = Object.fromEntries(p.assets.map((a) => [a.id, a]));
    const deliv = Object.fromEntries(p.deliverables.map((d) => [d.id, d]));

    if (!p.revisions.length) {
      el.revList.replaceChildren(h("div", { class: "empty card" }, "No update requests yet. Use the form to ask for changes."));
    } else {
      el.revList.replaceChildren(...[...p.revisions].reverse().map((r) => {
        const rel = r.related && r.related.kind === "asset" ? assets[r.related.id]
          : r.related && r.related.kind === "deliverable" ? deliv[r.related.id] : null;
        const atts = (r.attachments || []).map((id) => assets[id]).filter(Boolean);
        return h("div", { class: "rev-card" },
          h("div", { class: "rev-top" },
            h("span", { class: "rev-title" }, `Update #${r.number}`), statusPill(r.status)),
          h("div", { class: "rev-text", dir: "auto" }, r.text),
          rel ? h("div", { class: "rev-note" }, `About: ${rel.name}`) : null,
          atts.length ? h("div", { class: "sub-chips" }, atts.map((a) => mediaThumb(a, mediaUrl(a)))) : null,
          r.team_reply ? h("div", { class: "team-reply" }, h("b", {}, "BliphuB Team"), h("span", { dir: "auto" }, r.team_reply)) : null,
          h("div", { class: "rev-note" }, `Requested ${fmtDate(r.ts, true)}`));
      }));
    }

    if (!p.deliverables.length) {
      el.delivList.replaceChildren(h("div", { class: "empty", style: "grid-column:1/-1" }, "Updated designs from the team will appear here."));
    } else {
      el.delivList.replaceChildren(...[...p.deliverables].reverse().map((d) =>
        h("div", { class: "file-card" },
          mediaThumb(d, delivUrl(d)),
          h("div", { class: "file-info" },
            h("span", { class: "file-name", title: d.name }, `Version ${d.version} · ${d.name}`),
            h("span", { class: "file-sub" }, d.note || fmtDate(d.ts))),
          h("div", { class: "file-actions" },
            h("a", { class: "btn btn-ghost btn-sm", href: delivUrl(d, true) }, "Download")))));
    }
  }

  async function sendRevision(e) {
    e.preventDefault();
    const text = el.updText.value.trim();
    if (text.length < 5) { toast("Please describe what should be updated.", "error"); el.updText.focus(); return; }
    if (state.revPending.some((p) => !p.asset && !p.error)) { toast("Please wait for uploads to finish.", "error"); return; }
    const [kind, id] = (el.updRelated.value || ":").split(":");
    el.updSubmit.disabled = true;
    try {
      const res = await api(`/api/projects/${pid()}/revisions`, jsonBody("POST", {
        text, related_kind: kind, related_id: id,
        attachments: state.revPending.filter((p) => p.asset).map((p) => p.asset.id),
      }));
      state.project = res.project;
      el.updText.value = ""; state.revPending = [];
      renderRevPending(); renderAll(true);
      toast("Update request sent to the team.", "success");
    } catch (err) { toast(err.message, "error"); }
    finally { el.updSubmit.disabled = false; }
  }

  /* ------------------------------------------------------------ chat */
  async function sendMessage() {
    if (state.sending) return;
    const text = el.input.value.trim();
    if (state.pending.some((p) => !p.asset && !p.error)) { toast("Please wait for uploads to finish.", "error"); return; }
    const ready = state.pending.filter((p) => p.asset).map((p) => p.asset.id);
    if (!text && !ready.length) return;

    state.sending = true;
    el.send.disabled = true;
    state.project.messages.push({ id: "local", role: "user", content: text, attachments: ready, ts: new Date().toISOString() });
    el.input.value = ""; autosize();
    state.pending = []; renderPending();
    state.typing = true; renderMessages(true);

    try {
      const res = await api(`/api/projects/${pid()}/chat`, jsonBody("POST", { message: text, attachments: ready }));
      state.typing = false;
      state.project = res.project;
      renderAll(true);
      if (res.filled && res.filled.length) syncBrief(res.filled);
    } catch (err) {
      state.typing = false;
      renderMessages(true);
      el.messages.appendChild(h("div", { class: "error-note" }, err.message));
      el.messages.scrollTop = el.messages.scrollHeight;
    } finally {
      state.sending = false;
      el.send.disabled = false;
      el.input.focus();
    }
  }

  function autosize() {
    el.input.style.height = "auto";
    el.input.style.height = Math.min(el.input.scrollHeight, 150) + "px";
  }

  /* ------------------------------------------------------------ misc */
  function setTab(name) {
    state.tab = name;
    $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    $$(".panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${name}`));
    if (name === "chat") el.messages.scrollTop = el.messages.scrollHeight;
  }

  async function submitProject() {
    try {
      const res = await api(`/api/projects/${pid()}/submit`, { method: "POST" });
      state.project = res.project;
      renderAll(true);
      toast("Submitted. The team will reply here.", "success");
      setTab("chat");
    } catch (e) {
      toast(e.message, "error");
      if (e.data && e.data.missing) {
        setTab("brief");
        e.data.missing.forEach((k) => { const f = $(`#field-${k}`); if (f) f.classList.add("invalid"); });
        const first = $(`#f-${e.data.missing[0]}`);
        if (first) first.focus();
      }
    }
  }

  async function poll() {
    if (state.sending || document.hidden) return;
    try {
      const fresh = await api(`/api/projects/${pid()}`);
      if (fresh.updated === state.project.updated) return;
      const msgChanged = fresh.messages.length !== state.project.messages.length;
      state.project = fresh;
      renderRail(); renderFiles(); renderUpdates(); renderSubmit(); syncBrief();
      if (msgChanged) renderMessages(false);
    } catch (_) { /* offline: try again next tick */ }
  }

  function newProject() {
    if (!confirm("Start a new project? Your current project stays saved with the team.")) return;
    localStorage.removeItem(LS_KEY);
    location.reload();
  }

  function dragFiles(e) { return e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files"); }

  function bindEvents() {
    $$(".tab").forEach((t) => t.addEventListener("click", () => setTab(t.dataset.tab)));
    el.form.addEventListener("submit", (e) => { e.preventDefault(); sendMessage(); });
    el.input.addEventListener("input", autosize);
    el.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendMessage(); }
    });
    el.attach.addEventListener("click", () => el.fileInput.click());
    el.fileInput.addEventListener("change", () => {
      startUploads(Array.from(el.fileInput.files), state.pending, renderPending);
      el.fileInput.value = "";
    });
    el.dropzone.addEventListener("click", () => el.filesTabInput.click());
    el.dropzone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.filesTabInput.click(); } });
    el.filesTabInput.addEventListener("change", () => {
      startUploads(Array.from(el.filesTabInput.files), state.pending, renderPending, true);
      el.filesTabInput.value = "";
    });
    el.dropzone.addEventListener("dragover", (e) => { e.preventDefault(); el.dropzone.classList.add("over"); });
    el.dropzone.addEventListener("dragleave", () => el.dropzone.classList.remove("over"));
    el.dropzone.addEventListener("drop", (e) => {
      e.preventDefault(); el.dropzone.classList.remove("over");
      startUploads(Array.from(e.dataTransfer.files), state.pending, renderPending, true);
    });

    // Drag files anywhere onto the chat
    let depth = 0;
    el.chatWrap.addEventListener("dragenter", (e) => { if (dragFiles(e)) { depth++; el.chatWrap.classList.add("dragging"); } });
    el.chatWrap.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) el.chatWrap.classList.remove("dragging"); });
    el.chatWrap.addEventListener("dragover", (e) => { if (dragFiles(e)) e.preventDefault(); });
    el.chatWrap.addEventListener("drop", (e) => {
      if (!dragFiles(e)) return;
      e.preventDefault(); depth = 0; el.chatWrap.classList.remove("dragging");
      startUploads(Array.from(e.dataTransfer.files), state.pending, renderPending);
    });
    // Paste screenshots straight into the message box
    el.input.addEventListener("paste", (e) => {
      const files = Array.from(e.clipboardData ? e.clipboardData.files : []);
      if (files.length) { e.preventDefault(); startUploads(files, state.pending, renderPending); }
    });

    el.updForm.addEventListener("submit", sendRevision);
    el.updAttach.addEventListener("click", () => el.updInput.click());
    el.updInput.addEventListener("change", () => {
      startUploads(Array.from(el.updInput.files), state.revPending, renderRevPending);
      el.updInput.value = "";
    });
    el.submit.addEventListener("click", submitProject);
    $("#new-project").addEventListener("click", newProject);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
    window.addEventListener("dragover", (e) => { if (dragFiles(e)) e.preventDefault(); });
    window.addEventListener("drop", (e) => { if (dragFiles(e)) e.preventDefault(); });
  }

  init().catch((e) => {
    document.body.prepend(h("div", { class: "error-note", style: "margin:20px auto" }, `Could not load the portal: ${e.message}`));
  });
})();
