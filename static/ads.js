/* Meta Ads command centre. */

function adsEl(id) { return document.getElementById(id); }

function money(value, currency) {
  const num = Number(value || 0);
  const text = num.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return currency ? `${text} ${currency}` : text;
}

function metaStatusPill(status) {
  const active = String(status || "").toUpperCase() === "ACTIVE";
  return h("span", { class: `pill ${active ? "pill-live" : "pill-draft"}` },
    active ? "Active" : String(status || "—").toLowerCase());
}

async function loadStatus() {
  try {
    const data = await hubApi("/api/ads/status");
    const configured = data.meta && data.meta.configured;
    adsEl("ads-connect").classList.toggle("hidden", configured);
    if (configured) loadOverview();
    else {
      adsEl("ads-account").textContent = "Not connected yet — add your Meta token in Connections.";
      adsEl("campaign-count").textContent = "—";
      const tbody = adsEl("campaign-table").querySelector("tbody");
      tbody.textContent = "";
      tbody.appendChild(h("tr", {}, h("td", { colspan: "9", class: "muted" },
        "Connect Meta Ads to see your campaigns.")));
    }
  } catch (e) {
    toast(e.message, "error");
    adsEl("ads-connect").classList.remove("hidden");
  }
}

async function loadOverview() {
  const preset = adsEl("ads-preset").value;
  adsEl("ads-refresh").disabled = true;
  try {
    const data = await hubApi(`/api/ads/overview?date_preset=${encodeURIComponent(preset)}`);
    const acct = data.account || {};
    const ov = data.overview || {};
    const cur = acct.currency || "";
    adsEl("ads-account").textContent =
      `${acct.name || "Ad account"} · ${acct.id || ""} · ${acct.status_label || ""} · ${acct.timezone || ""}`;
    adsEl("m-spend").textContent = money(ov.spend, cur);
    adsEl("m-spend-cur").textContent = `${preset.replace(/_/g, " ")}`;
    adsEl("m-results").textContent = Number(ov.results || 0).toLocaleString();
    adsEl("m-results-label").textContent = ov.results_label || "results";
    adsEl("m-ctr").textContent = `${Number(ov.ctr || 0).toFixed(2)}%`;
    adsEl("m-cpc").textContent = money(ov.cpc, cur);
    adsEl("m-cpm").textContent = money(ov.cpm, cur);
    adsEl("m-roas").textContent = Number(ov.roas || 0) ? `${Number(ov.roas).toFixed(2)}×` : "—";
    renderCampaigns(data.campaigns || [], cur);
    if (data.insights_error) toast("Campaign insights: " + data.insights_error, "info");
  } catch (e) {
    toast(e.message, "error");
    adsEl("ads-connect").classList.remove("hidden");
    adsEl("ads-account").textContent = "Could not read the Meta account.";
  } finally {
    adsEl("ads-refresh").disabled = false;
  }
}

function renderCampaigns(campaigns, currency) {
  const tbody = adsEl("campaign-table").querySelector("tbody");
  tbody.textContent = "";
  adsEl("campaign-count").textContent = `${campaigns.length} campaign${campaigns.length === 1 ? "" : "s"}`;
  if (!campaigns.length) {
    tbody.appendChild(h("tr", {}, h("td", { colspan: "9", class: "muted" }, "No campaigns in this account yet.")));
    return;
  }
  for (const c of campaigns) {
    const isActive = String(c.effective_status || c.status || "").toUpperCase() === "ACTIVE";
    const btn = h("button", {
      class: "btn btn-ghost btn-sm", type: "button",
      onClick: async () => {
        const verb = isActive ? "pause" : "activate";
        if (!confirm(`${verb[0].toUpperCase() + verb.slice(1)} “${c.name}”?`)) return;
        btn.disabled = true;
        try {
          await hubApi(`/api/ads/campaigns/${encodeURIComponent(c.id)}/status`,
            hubJson("POST", { status: isActive ? "PAUSED" : "ACTIVE" }));
          toast(`Campaign ${verb}d`, "success");
          loadOverview();
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
        }
      },
    }, isActive ? "Pause" : "Activate");
    tbody.appendChild(h("tr", {},
      h("td", { class: "name" }, c.name, h("small", {}, c.objective || "")),
      h("td", {}, metaStatusPill(c.effective_status || c.status)),
      h("td", { class: "num" }, c.budget ? money(c.budget, currency) + (c.budget_type === "daily" ? "/day" : "") : "—"),
      h("td", { class: "num" }, money(c.spend, currency)),
      h("td", { class: "num" }, `${Number(c.results || 0).toLocaleString()} ${c.results_label || ""}`),
      h("td", { class: "num" }, `${Number(c.ctr || 0).toFixed(2)}%`),
      h("td", { class: "num" }, c.cpc ? money(c.cpc, currency) : "—"),
      h("td", { class: "num" }, c.roas ? `${Number(c.roas).toFixed(2)}×` : "—"),
      h("td", {}, btn)));
  }
}

function renderAdvice(data) {
  const log = adsEl("advice-log");
  const item = h("div", { class: "advice-item" });
  const answer = h("div", { class: "a" });
  renderRich(answer, data.answer || "");
  item.appendChild(h("div", { class: "q" }, data.question || ""));
  item.appendChild(answer);
  item.appendChild(h("div", { class: "ai-meta" },
    `${data.provider_label || data.provider || ""}${data.model ? " · " + data.model : ""}`));
  log.prepend(item);
}

async function askAdvice(e) {
  e.preventDefault();
  const input = adsEl("advice-input");
  const question = input.value.trim();
  if (!question) return;
  const btn = adsEl("advice-form").querySelector("button");
  btn.disabled = true;
  btn.textContent = "Thinking…";
  const thinking = h("div", { class: "advice-item", id: "advice-thinking" },
    h("div", { class: "q" }, question),
    h("div", { class: "muted" }, "Reading live Meta data and analysing…"));
  adsEl("advice-log").prepend(thinking);
  try {
    const data = await hubApi("/api/ads/advice", hubJson("POST", {
      question,
      date_preset: adsEl("ads-preset").value,
    }));
    thinking.remove();
    data.question = question;
    renderAdvice(data);
    input.value = "";
  } catch (err) {
    thinking.remove();
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Ask";
  }
}

function postForm(url, formData) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-CSRF", HUB_CSRF);
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error((data && data.error) || `Request failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("Network error."));
    xhr.send(formData);
  });
}

async function createDraft(e) {
  e.preventDefault();
  const form = e.target;
  const btn = form.querySelector("button[type=submit]");
  const data = new FormData(form);
  btn.disabled = true;
  btn.textContent = "Creating…";
  try {
    const res = await postForm("/api/ads/draft", data);
    const d = res.draft || {};
    toast("Paused draft created. Review it in Ads Manager.", "success");
    adsEl("advice-log").prepend(h("div", { class: "advice-item" },
      h("div", { class: "q" }, "New campaign draft"),
      h("p", {}, `Campaign: ${d.campaign ? d.campaign.name : "—"}`),
      h("p", {}, d.ad ? "Ad creative and paused ad created." : "Campaign and ad set created (paused)."),
      h("p", { class: "muted" }, d.note || "")));
    form.reset();
    loadOverview();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Create paused draft";
  }
}

document.addEventListener("DOMContentLoaded", () => {
  adsEl("ads-refresh").addEventListener("click", loadOverview);
  adsEl("ads-preset").addEventListener("change", loadOverview);
  adsEl("advice-form").addEventListener("submit", askAdvice);
  adsEl("draft-form").addEventListener("submit", createDraft);
  loadStatus();
});
