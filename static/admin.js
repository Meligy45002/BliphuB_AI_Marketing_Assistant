/* BliphuB team console */
(() => {
  const state = { list: [], selected: null, project: null, drafts: {}, gen: null, genDraft: { kind: "image", source: "", prompt: "", denoise: 0.6 } };
  const listEl = $("#admin-list");
  const detailEl = $("#admin-detail");

  const FIELD_LABELS = {
    client_name: "Name", email: "Email", company: "Company", project_name: "Project",
    project_type: "Type", goals: "Goals", audience: "Audience", style: "Style & colours",
    deliverables: "Deliverables", deadline: "Deadline", notes: "Notes",
  };
  const mediaUrl = (a) => `/media/${state.project.id}/${a.file}`;
  const delivUrl = (d, dl) => `/deliverables/${state.project.id}/${d.file}${dl ? "?download=1" : ""}`;

  /* ---------------------------------------------------------- list */
  async function loadList(keepSelection = true) {
    const data = await api("/api/admin/projects");
    state.list = data.projects;
    $("#count-projects").textContent = state.list.length;
    renderList();
    if (keepSelection && state.selected) await openProject(state.selected, false);
  }

  function renderList() {
    if (!state.list.length) {
      listEl.replaceChildren(h("div", { class: "empty" }, "No client projects yet."));
      return;
    }
    listEl.replaceChildren(...state.list.map((p) =>
      h("div", { class: `row${p.id === state.selected ? " active" : ""}`, onClick: () => openProject(p.id) },
        h("div", { class: "row-top" }, h("span", { class: "row-name" }, p.name), statusPill(p.status)),
        h("div", { class: "row-sub" },
          h("span", {}, p.client || "Unknown client"),
          h("span", {}, `${p.files} file${p.files === 1 ? "" : "s"}`),
          p.open_updates ? h("span", { style: "color:var(--warn);font-weight:600" }, `${p.open_updates} open update${p.open_updates === 1 ? "" : "s"}`) : null),
        h("div", { class: "row-sub" }, `Ref ${p.ref} · updated ${fmtDate(p.updated, true)}`))));
  }

  async function openProject(id, scrollTop = true) {
    state.selected = id;
    try {
      state.project = await api(`/api/admin/projects/${id}`);
    } catch (e) { toast(e.message, "error"); return; }
    try { state.gen = await api("/api/admin/generate/status"); } catch (_) { /* keep last */ }
    renderList();
    renderDetail();
    if (scrollTop) detailEl.scrollTop = 0;
  }

  /* -------------------------------------------------------- detail */
  function renderDetail() {
    const p = state.project;
    const b = p.brief;
    const assets = Object.fromEntries(p.assets.map((a) => [a.id, a]));
    const deliv = Object.fromEntries(p.deliverables.map((d) => [d.id, d]));

    const statusSel = h("select", { onChange: async (e) => {
      try { state.project = await api(`/api/admin/projects/${p.id}`, jsonBody("PATCH", { status: e.target.value })); toast("Status updated.", "success"); await loadList(false); renderDetail(); }
      catch (err) { toast(err.message, "error"); }
    } }, ["draft", "submitted", "in_progress", "delivered"].map((s) =>
      h("option", { value: s, selected: s === p.status }, STATUS_LABELS[s])));

    const briefRows = Object.keys(FIELD_LABELS).flatMap((k) => b[k]
      ? [h("dt", {}, FIELD_LABELS[k]), h("dd", { dir: "auto" }, b[k])] : []);

    const revCards = [...p.revisions].reverse().map((r) => revisionCard(r, assets, deliv));

    const revSelect = h("select", { id: "deliver-rev" },
      h("option", { value: "" }, "Not linked to a request"),
      p.revisions.filter((r) => r.status !== "completed").map((r) => h("option", { value: r.id }, `Update #${r.number}`)));
    const fileIn = h("input", { type: "file", id: "deliver-file", accept: "image/*,video/*" });
    const noteIn = h("input", { type: "text", id: "deliver-note", placeholder: "Note for the client (optional)", style: "flex:1;min-width:200px" });
    const sendBtn = h("button", { class: "btn btn-teal btn-sm", type: "button", onClick: async () => {
      const f = fileIn.files[0];
      if (!f) { toast("Choose an image or video first.", "error"); return; }
      sendBtn.disabled = true; sendBtn.textContent = "Sending…";
      try {
        await uploadFile(`/api/admin/projects/${p.id}/deliverables`, f, null,
          { note: noteIn.value, revision_id: revSelect.value }, "file");
        toast("Design sent to the client.", "success");
        await openProject(p.id, false); await loadList(false);
      } catch (err) { toast(err.message, "error"); sendBtn.disabled = false; sendBtn.textContent = "Send to client"; }
    } }, "Send to client");

    const convo = p.messages.map((m) => h("div", { class: "convo-line" },
      h("b", {}, m.role === "user" ? "Client" : m.role === "team" ? "Team" : "Assistant"),
      h("span", { dir: "auto" }, m.content || ""),
      (m.attachments || []).length ? h("span", { class: "muted" }, ` [${m.attachments.length} attachment(s)]`) : null));

    detailEl.replaceChildren(
      h("div", { class: "detail-head" },
        h("div", {}, h("h2", {}, b.project_name || "Untitled project"),
          h("div", { class: "muted" }, `Ref ${p.ref} · started ${fmtDate(p.created)} · ${b.client_name || "unknown client"}${b.email ? " · " + b.email : ""}`)),
        statusSel),

      h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Project brief")),
        briefRows.length ? h("dl", { class: "brief" }, briefRows) : h("div", { class: "empty" }, "The client hasn't provided any details yet.")),

      h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `Client files (${p.assets.length})`)),
        p.assets.length
          ? h("div", { class: "file-grid" }, p.assets.map((a) => h("div", { class: "file-card" },
              mediaThumb(a, mediaUrl(a)),
              h("div", { class: "file-info" }, h("span", { class: "file-name", title: a.name }, a.name),
                h("span", { class: "file-sub" }, `${a.kind} · ${fmtSize(a.size)}`)),
              h("div", { class: "file-actions" }, h("a", { class: "btn btn-ghost btn-sm", href: mediaUrl(a), download: a.name }, "Download")))))
          : h("div", { class: "empty" }, "No files uploaded.")),

      h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `Design update requests (${p.revisions.length})`)),
        revCards.length ? h("div", { class: "stack" }, revCards) : h("div", { class: "empty" }, "No update requests.")),

      h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Send an updated design")),
        h("p", { class: "card-sub" }, "The client sees it under Design updates and gets a message in their chat."),
        h("div", { class: "row-inline" }, fileIn, revSelect, noteIn, sendBtn),
        p.deliverables.length ? h("div", { class: "file-grid" }, [...p.deliverables].reverse().map((d) => h("div", { class: "file-card" },
          mediaThumb(d, delivUrl(d)),
          h("div", { class: "file-info" }, h("span", { class: "file-name", title: d.name }, `v${d.version} · ${d.name}`), h("span", { class: "file-sub" }, d.note || fmtDate(d.ts)))))) : null),

      generateCard(p),

      h("div", { class: "card" },
        h("details", { class: "convo" }, h("summary", {}, `Conversation (${p.messages.length} messages)`), convo)),
    );
  }

  function revisionCard(r, assets, deliv) {
    const rel = r.related && r.related.kind === "asset" ? assets[r.related.id]
      : r.related && r.related.kind === "deliverable" ? deliv[r.related.id] : null;
    const atts = (r.attachments || []).map((id) => assets[id]).filter(Boolean);
    const reply = h("textarea", { class: "reply-box", dir: "auto", placeholder: "Reply to the client (shown in their chat)…" });
    reply.value = state.drafts[r.id] !== undefined ? state.drafts[r.id] : (r.team_reply || "");
    reply.addEventListener("input", () => { state.drafts[r.id] = reply.value; });  // survive re-renders
    const status = h("select", {}, ["requested", "in_progress", "completed"].map((s) =>
      h("option", { value: s, selected: s === r.status }, STATUS_LABELS[s] || s)));
    const save = h("button", { class: "btn btn-primary btn-sm", type: "button", onClick: async () => {
      save.disabled = true;
      try {
        state.project = await api(`/api/admin/projects/${state.project.id}/revisions/${r.id}`,
          jsonBody("PATCH", { status: status.value, team_reply: reply.value }));
        delete state.drafts[r.id];
        toast("Saved.", "success"); await loadList(false); renderDetail();
      } catch (e) { toast(e.message, "error"); save.disabled = false; }
    } }, "Save");
    return h("div", { class: "rev-card" },
      h("div", { class: "rev-top" }, h("span", { class: "rev-title" }, `Update #${r.number}`), statusPill(r.status)),
      h("div", { class: "rev-text", dir: "auto" }, r.text),
      rel ? h("div", { class: "rev-note" }, `About: ${rel.name}`) : null,
      atts.length ? h("div", { class: "sub-chips" }, atts.map((a) => mediaThumb(a, mediaUrl(a)))) : null,
      h("div", { class: "rev-note" }, `Requested ${fmtDate(r.ts, true)}`),
      reply,
      h("div", { class: "row-inline" }, status, save));
  }


  /* ------------------------------------------------ AI generation */
  const genUrl = (g) => `/api/admin/generated/${state.project.id}/${g.file}`;

  function briefPrompt(b) {
    const bits = [];
    if (b.project_type) bits.push(`${b.project_type}${b.company ? " for " + b.company : ""}`);
    if (b.goals) bits.push(b.goals);
    if (b.style) bits.push(b.style);
    if (b.audience) bits.push(`aimed at ${b.audience}`);
    return bits.join(". ");
  }

  function generateCard(p) {
    const d = state.genDraft;
    const images = p.assets.filter((a) => a.kind === "image");
    if (!images.some((a) => a.id === d.source)) d.source = images.length ? images[0].id : "";
    const info = state.gen;

    const banner = !info ? null
      : !info.online ? h("div", { class: "error-note", style: "max-width:none;margin-bottom:12px;align-self:auto" },
          "Cloudflare keys are missing. Add CF_ACCOUNT_ID and CF_API_TOKEN to .env and restart the app.")
      : null;

    const kindSel = h("select", { onChange: (e) => { d.kind = e.target.value; renderDetail(); } },
      h("option", { value: "image", selected: true }, "Design (image)"));
    const srcSel = h("select", { onChange: (e) => { d.source = e.target.value; } },
      images.length ? images.map((a) => h("option", { value: a.id, selected: a.id === d.source }, a.name))
        : [h("option", { value: "" }, "No client images yet")]);
    const prompt = h("textarea", { class: "reply-box", dir: "auto", placeholder: "Describe the change, e.g. change the background to dark purple, keep the logo" });
    prompt.value = d.prompt || "";
    prompt.addEventListener("input", () => { d.prompt = prompt.value; });
    const fill = h("button", { type: "button", class: "btn btn-ghost btn-sm", onClick: () => {
      const t = briefPrompt(p.brief); if (!t) { toast("The brief is empty.", "error"); return; }
      d.prompt = t; prompt.value = t; } }, "Fill from brief");
    const denoiseVal = h("span", { class: "muted" }, String(d.denoise));
    const slider = h("input", { type: "range", min: "0.2", max: "0.95", step: "0.05", value: String(d.denoise),
      onInput: (e) => { d.denoise = parseFloat(e.target.value); denoiseVal.textContent = e.target.value; } });
    const go = h("button", { class: "btn btn-primary btn-sm", type: "button", onClick: async () => {
      go.disabled = true; go.textContent = "Starting…";
      try {
        await api(`/api/admin/projects/${p.id}/generate`, jsonBody("POST",
          { kind: d.kind, asset_id: d.source, prompt: d.prompt, denoise: d.denoise }));
        toast("Generation started. It can take a few minutes.", "success");
        await openProject(p.id, false);
      } catch (e) { toast(e.message, "error"); go.disabled = false; go.textContent = "Generate"; }
    } }, "Generate");

    const gens = [...p.generations].reverse().map((g) => generationRow(p, g));

    return h("div", { class: "card" },
      h("div", { class: "card-head" }, h("h2", {}, "Generate with AI")),
      h("p", { class: "card-sub" }, "Create a new design or design from one of the client's images (Cloudflare AI). Preview it, then send it to the client."),
      banner,
      h("div", { class: "row-inline", style: "margin-top:0" }, kindSel, srcSel),
      h("div", { class: "row-inline" }, prompt),
      h("div", { class: "row-inline" }, fill,
        d.kind === "image" ? [h("label", { class: "muted" }, "(not used): "), slider, denoiseVal] : null,
        go),
      gens.length ? h("div", { class: "stack", style: "margin-top:16px" }, gens) : null);
  }

  function generationRow(p, g) {
    const key = `gen:${g.id}`;
    const dr = state.drafts[key] || (state.drafts[key] = { note: "", rev: "" });
    let preview;
    if (g.status === "done") preview = mediaThumb({ kind: g.kind, name: g.name }, genUrl(g));
    else preview = h("div", { class: "p-thumb", style: "width:120px;height:90px;border-radius:10px" }, g.status === "running" ? "…" : "!");

    let body;
    if (g.status === "running") {
      body = h("div", { class: "muted" }, "Generating… this can take several minutes. You can leave this page open.");
    } else if (g.status === "error") {
      body = h("div", { style: "color:var(--danger)" }, g.error || "Generation failed.");
    } else {
      const note = h("input", { type: "text", placeholder: "Note for the client (optional)", style: "flex:1;min-width:160px" });
      note.value = dr.note; note.addEventListener("input", () => { dr.note = note.value; });
      const rev = h("select", {}, h("option", { value: "" }, "Not linked to a request"),
        p.revisions.filter((r) => r.status !== "completed").map((r) => h("option", { value: r.id, selected: r.id === dr.rev }, `Update #${r.number}`)));
      rev.addEventListener("change", () => { dr.rev = rev.value; });
      const send = h("button", { class: "btn btn-teal btn-sm", type: "button", disabled: g.sent, onClick: async () => {
        send.disabled = true;
        try {
          state.project = await api(`/api/admin/projects/${p.id}/generations/${g.id}/send`,
            jsonBody("POST", { note: dr.note, revision_id: dr.rev }));
          delete state.drafts[key]; toast("Sent to the client.", "success"); await loadList(false); renderDetail();
        } catch (e) { toast(e.message, "error"); send.disabled = false; }
      } }, g.sent ? "Sent ✓" : "Approve & send");
      body = h("div", { class: "row-inline", style: "margin-top:0" }, note, rev, send);
    }
    const discard = h("button", { class: "btn btn-danger-ghost btn-sm", type: "button", onClick: async () => {
      if (!confirm("Discard this generation?")) return;
      try { state.project = await api(`/api/admin/projects/${p.id}/generations/${g.id}`, { method: "DELETE" }); delete state.drafts[key]; renderDetail(); }
      catch (e) { toast(e.message, "error"); }
    } }, "Discard");

    return h("div", { class: "rev-card", style: "display:flex;gap:14px;align-items:flex-start" },
      preview,
      h("div", { style: "flex:1;min-width:0" },
        h("div", { class: "rev-top" }, h("span", { class: "rev-title" }, g.kind === "video" ? "Video" : "Design"),
          h("span", { class: "muted" }, fmtDate(g.ts, true))),
        h("div", { class: "rev-note", style: "margin:0 0 8px", dir: "auto" }, g.prompt),
        body),
      discard);
  }

  // Refresh while a generation is running (re-render only when something changed)
  setInterval(async () => {
    if (document.hidden || !state.project) return;
    if (!state.project.generations.some((g) => g.status === "running")) return;
    try {
      const fresh = await api(`/api/admin/projects/${state.project.id}`);
      const sig = (x) => JSON.stringify(x.generations.map((g) => [g.id, g.status]));
      if (sig(fresh) !== sig(state.project)) { state.project = fresh; renderDetail(); loadList(false); }
    } catch (_) { /* ignore */ }
  }, 4000);

  /* ----------------------------------------------- knowledge base */
  const kbStatus = $("#kb-status");
  function setKb(msg, err = false) { kbStatus.textContent = msg; kbStatus.classList.toggle("error", err); }

  async function loadDocs() {
    const data = await api("/api/admin/documents");
    const list = $("#doc-list");
    list.replaceChildren(...data.documents.map((d) =>
      h("li", {}, h("span", { class: "doc-name", title: d.name }, d.name), h("span", { class: "doc-size" }, `${d.size_kb} KB`),
        h("button", { class: "btn btn-danger-ghost btn-sm", type: "button", onClick: async () => {
          await api(`/api/admin/documents/${encodeURIComponent(d.name)}`, { method: "DELETE" });
          setKb(`Removed ${d.name}. Rebuild the index to apply.`); loadDocs();
        } }, "Remove"))));
    $("#doc-empty").classList.toggle("hidden", data.documents.length > 0);
  }

  $("#kb-input").addEventListener("change", async (e) => {
    const input = e.target;
    if (!input.files.length) return;
    const form = new FormData();
    for (const f of input.files) form.append("files", f);
    setKb("Uploading…");
    try {
      const data = await api("/api/admin/documents/upload", { method: "POST", body: form });
      setKb(data.errors.length ? data.errors.join(" ") : `Added ${data.saved.length} file(s). Rebuild the index to apply.`, data.errors.length > 0);
    } catch (err) { setKb(err.message, true); }
    input.value = ""; loadDocs();
  });

  $("#rebuild-btn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true; setKb("Rebuilding index… this can take a while for large files.");
    try {
      const data = await api("/api/admin/rebuild", { method: "POST" });
      setKb(`Index rebuilt: ${data.chunks_indexed} chunks indexed.`);
    } catch (err) { setKb(err.message, true); }
    btn.disabled = false;
  });

  $("#wipe-btn").addEventListener("click", async () => {
    if (!confirm("This deletes all knowledge-base documents and the vector index (client projects are NOT affected). Continue?")) return;
    await api("/api/admin/wipe", { method: "POST" });
    setKb("Knowledge base cleared."); loadDocs();
  });

  /* ------------------------------------------------------------ tabs */
  $$(".admin-top .tab").forEach((t) => t.addEventListener("click", () => {
    $$(".admin-top .tab").forEach((x) => x.classList.toggle("active", x === t));
    $("#view-projects").classList.toggle("hidden", t.dataset.tab !== "projects");
    $("#view-kb").classList.toggle("hidden", t.dataset.tab !== "kb");
    if (t.dataset.tab === "kb") loadDocs();
  }));

  api("/api/admin/generate/status").then((g) => { state.gen = g; }).catch(() => {});
  loadList().catch((e) => toast(e.message, "error"));
  // Background refresh: update the list; refresh the open project only if the
  // team member isn't typing, so an unsent reply is never wiped.
  setInterval(async () => {
    if (document.hidden) return;
    try {
      await loadList(false);
      if (state.selected && !detailEl.contains(document.activeElement)) {
        const fresh = await api(`/api/admin/projects/${state.selected}`);
        if (fresh.updated !== state.project.updated) { state.project = fresh; renderDetail(); }
      }
    } catch (_) { /* ignore */ }
  }, 30000);
})();
