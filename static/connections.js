/* Connections: profile, password, AI keys, Telegram, Meta, accounts. */

const conn = { settings: null, me: null, fieldsDirty: new Set() };

function cEl(id) { return document.getElementById(id); }

/* --------------------------------------------------------------- profile */
async function saveProfile(e) {
  e.preventDefault();
  try {
    const data = await hubApi("/api/hub/profile", hubJson("PATCH", {
      name: cEl("profile-name").value,
      title: cEl("profile-title").value,
      email: cEl("profile-email").value,
    }));
    toast("Profile saved", "success");
    const strong = document.querySelector(".rail-user strong");
    if (strong) strong.textContent = data.user.name;
  } catch (err) { toast(err.message, "error"); }
}

async function savePassword(e) {
  e.preventDefault();
  try {
    await hubApi("/api/hub/password", hubJson("POST", {
      current: cEl("pw-current").value,
      new: cEl("pw-new").value,
      confirm: cEl("pw-confirm").value,
    }));
    cEl("password-form").reset();
    toast("Password updated", "success");
  } catch (err) { toast(err.message, "error"); }
}

/* -------------------------------------------------------------- settings */
function providerCard(p) {
  const on = p.configured;
  return h("div", { class: "provider" + (on ? " on" : "") },
    h("strong", {}, h("span", { class: "dot" }), p.label),
    h("small", {}, p.model ? `model: ${p.model}` : (p.kind === "video" ? "local renderer" : "")),
    h("small", {}, on ? (p.free ? "free · ready" : "ready · paid") : `needs ${p.missing.join(", ") || "setup"}`),
    p.signup && !on
      ? h("small", {}, h("a", { href: p.signup, target: "_blank", rel: "noopener" }, "Get a free key →"))
      : null,
    p.note ? h("small", { title: p.note }, p.note.length > 90 ? p.note.slice(0, 88) + "…" : p.note) : null);
}

function renderProviders(status) {
  const box = cEl("provider-status");
  if (!box) return;
  box.textContent = "";
  if (!status) {
    box.appendChild(h("p", { class: "muted" }, "Only managers can see provider details."));
    return;
  }
  const rows = [
    ...(status.text || []).map((p) => ({ ...p, kind: "text" })),
    ...(status.image || []).map((p) => ({ ...p, kind: "image" })),
    ...(status.video || []).map((p) => ({ ...p, kind: "video" })),
  ];
  // Text providers first, then image, then video; ready ones first.
  rows.sort((a, b) => (a.kind === b.kind ? Number(b.configured) - Number(a.configured) : 0));
  rows.forEach((p) => box.appendChild(providerCard(p)));
}

function fieldInput(field) {
  const id = "set-" + field.key;
  let input;
  if (field.type === "select") {
    input = h("select", { id, class: "setting-input", "data-key": field.key });
    (field.options || []).forEach((opt) => {
      const value = Array.isArray(opt) ? opt[0] : opt;
      const label = Array.isArray(opt) ? opt[1] : opt;
      const option = h("option", { value }, label);
      if (String(field.value) === String(value)) option.selected = true;
      input.appendChild(option);
    });
  } else if (field.type === "number") {
    input = h("input", {
      id, class: "setting-input", "data-key": field.key, type: "number",
      min: field.min || 1, max: field.max || 10, value: field.value || "",
    });
  } else {
    input = h("input", {
      id, class: "setting-input", "data-key": field.key,
      type: field.secret ? "password" : "text",
      value: field.value || "",
      placeholder: field.secret && field.is_set ? "saved (hidden)" : "not set",
      autocomplete: "off", spellcheck: "false",
    });
    input.addEventListener("input", () => conn.fieldsDirty.add(field.key));
  }
  const wrap = h("div", { class: "field" },
    h("label", { for: id }, field.label),
    input,
    field.help ? h("div", { class: "hint" }, field.help,
      field.link ? h("a", { href: field.link, target: "_blank", rel: "noopener" }, " Open →") : null) : null);
  if (field.secret && field.is_set) {
    const clear = h("button", {
      class: "btn btn-danger-ghost btn-sm", type: "button", title: "Remove this key",
      onClick: () => {
        input.value = "__CLEAR__";
        input.type = "text";
        conn.fieldsDirty.add(field.key);
        toast("Will be cleared when you save", "info");
      },
    }, "Clear");
    wrap.appendChild(h("div", { class: "secret-row" }, clear));
  }
  return wrap;
}

function renderSettings(data) {
  conn.settings = data;
  const box = cEl("settings-groups");
  if (!box) return;
  box.textContent = "";
  if (!data.is_manager) {
    box.appendChild(h("p", { class: "muted" }, "Ask a manager to change API keys."));
    return;
  }
  const groups = new Map();
  (data.fields || []).forEach((f) => {
    if (!groups.has(f.group)) groups.set(f.group, []);
    groups.get(f.group).push(f);
  });
  for (const [group, fields] of groups) {
    const grid = h("div", { class: "settings-fields" });
    fields.forEach((f) => grid.appendChild(fieldInput(f)));
    box.appendChild(h("div", { class: "settings-group" },
      h("h3", {}, group), grid));
  }
}

async function loadSettings() {
  try {
    const data = await hubApi("/api/hub/settings");
    conn.settings = data;
    renderProviders(data.providers);
    renderSettings(data);
    renderTelegram(data.telegram);
  } catch (e) {
    toast("Could not load settings: " + e.message, "error");
  }
}

function collectSettings() {
  const values = {};
  document.querySelectorAll(".setting-input").forEach((input) => {
    const key = input.dataset.key;
    const original = (conn.settings.fields.find((f) => f.key === key) || {}).value;
    if (input.value === original && !conn.fieldsDirty.has(key)) return;
    if (input.type === "password" && input.value.startsWith("••••")) return;
    values[key] = input.value;
  });
  return values;
}

async function saveSettings(e) {
  e.preventDefault();
  const values = collectSettings();
  if (!Object.keys(values).length) {
    cEl("settings-note").textContent = "Nothing changed.";
    return;
  }
  const btn = e.target.querySelector("button[type=submit]");
  btn.disabled = true;
  cEl("settings-note").textContent = "Saving…";
  try {
    const data = await hubApi("/api/hub/settings", hubJson("POST", { values }));
    conn.fieldsDirty.clear();
    cEl("settings-note").textContent = `${data.changed} setting(s) saved.`;
    toast("Settings saved", "success");
    renderProviders(data.settings.providers);
    renderSettings(data.settings);
    renderTelegram(data.settings.telegram);
    refreshHubStatus();
    if (data.settings.meta && data.settings.meta.configured) {
      toast("Meta Ads connected", "success");
    }
  } catch (err) {
    cEl("settings-note").textContent = "";
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
}

/* --------------------------------------------------------------- testing */
async function runTest(kind) {
  const box = cEl("test-result");
  const labels = { ai: "AI model", meta: "Meta Ads", telegram: "Telegram" };
  box.className = "status-line";
  box.textContent = `Testing ${labels[kind]}…`;
  try {
    const data = await hubApi(`/api/hub/test/${kind}`, { method: "POST" });
    box.className = "status-line ok";
    if (kind === "ai") {
      box.textContent = `✓ ${data.provider} (${data.model}) replied: “${data.reply || "OK"}”${data.free ? " · free" : ""}`;
    } else if (kind === "meta") {
      box.textContent = `✓ Meta account “${data.account.name}” (${data.account.currency}) is reachable.`;
    } else {
      box.textContent = `✓ Telegram bot @${data.username} is reachable.`;
    }
  } catch (err) {
    box.className = "status-line err";
    box.textContent = "✗ " + err.message;
  }
}

/* -------------------------------------------------------------- telegram */
function renderTelegram(tg) {
  const box = cEl("tg-body");
  const pill = cEl("tg-pill");
  if (!box) return;
  box.textContent = "";
  tg = tg || {};
  if (!tg.configured) {
    pill.textContent = "not configured";
    pill.className = "pill pill-draft";
    box.appendChild(h("p", { class: "muted" },
      "A manager needs to add a free Telegram bot token in AI models & integrations below. " +
      "Create a bot with @BotFather, then paste the token."));
    return;
  }
  pill.textContent = tg.running ? "bot online" : "bot offline";
  pill.className = "pill " + (tg.running ? "pill-live" : "pill-draft");
  const username = tg.username || "";
  const botUrl = username ? `https://t.me/${username}` : "";
  box.appendChild(h("div", { class: "tg-box" },
    h("p", { class: "muted" },
      tg.running ? "The bot is running. Link your Telegram once, then use the AI from your phone." :
      "The bot token is saved but the bot is not running. Restart the app or re-save the token."),
    username ? h("p", {}, "Bot: ", h("a", { href: botUrl, target: "_blank", rel: "noopener" }, "@" + username)) : null,
    h("button", { class: "btn btn-teal", type: "button", onClick: getTelegramCode }, "Get Telegram link code"),
    h("div", { id: "tg-code-area" }),
    document.body.dataset.tgLinked === "1"
      ? h("button", { class: "btn btn-danger-ghost btn-sm", type: "button", onClick: unlinkTelegram }, "Disconnect my Telegram")
      : null));
}

async function getTelegramCode() {
  try {
    const data = await hubApi("/api/hub/telegram/link-code", { method: "POST" });
    const area = cEl("tg-code-area");
    area.textContent = "";
    area.appendChild(h("div", { class: "tg-code" }, data.code));
    area.appendChild(h("ol", { class: "tg-steps" },
      h("li", {}, "Open Telegram and start a chat with your company bot."),
      h("li", {}, "Send: ", h("code", {}, `/link ${data.code}`)),
      h("li", {}, "The code works for 20 minutes, once.")));
    const link = data.bot_username ? `https://t.me/${data.bot_username}` : "";
    if (link) {
      area.appendChild(h("a", { class: "btn btn-ghost btn-sm", href: link, target: "_blank", rel: "noopener" },
        "Open Telegram bot"));
    }
    area.appendChild(h("button", {
      class: "btn btn-ghost btn-sm", type: "button",
      onClick: () => copyText(`/link ${data.code}`),
    }, "Copy command"));
  } catch (e) { toast(e.message, "error"); }
}

async function unlinkTelegram() {
  try {
    await hubApi("/api/hub/telegram/unlink", { method: "POST" });
    document.body.dataset.tgLinked = "0";
    toast("Telegram disconnected", "success");
    loadSettings();
  } catch (e) { toast(e.message, "error"); }
}

/* -------------------------------------------------------------- accounts */
function renderAccounts(users, me) {
  const tbody = cEl("accounts-table").querySelector("tbody");
  tbody.textContent = "";
  cEl("accounts-count").textContent = String(users.length);
  for (const u of users) {
    const isMe = me && me.id === u.id;
    const role = h("select", { style: "font-size:11.5px;padding:3px 5px;border:1px solid var(--border);border-radius:6px;background:#fff" });
    ["employee", "manager", "owner"].forEach((r) => {
      const opt = h("option", { value: r }, r);
      if (u.role === r) opt.selected = true;
      role.appendChild(opt);
    });
    role.addEventListener("change", async () => {
      try {
        await hubApi(`/api/hub/users/${encodeURIComponent(u.id)}`, hubJson("PATCH", { role: role.value }));
        toast(`${u.name} is now ${role.value}`, "success");
      } catch (e) { toast(e.message, "error"); loadAccounts(); }
    });
    tbody.appendChild(h("tr", {},
      h("td", { class: "name" }, u.name, h("small", {}, u.title || "")),
      h("td", {}, u.username),
      h("td", {}, role),
      h("td", {}, u.telegram_linked ? "✓ linked" : "—"),
      h("td", {}, h("span", { class: `pill ${u.active ? "pill-live" : "pill-draft"}` },
        u.active ? "active" : "disabled")),
      h("td", {}, h("button", {
        class: "btn btn-ghost btn-sm", type: "button", disabled: isMe,
        onClick: async () => {
          try {
            await hubApi(`/api/hub/users/${encodeURIComponent(u.id)}`,
              hubJson("PATCH", { active: !u.active }));
            toast(u.active ? "Account disabled" : "Account enabled", "success");
            loadAccounts();
          } catch (e) { toast(e.message, "error"); }
        },
      }, u.active ? "Disable" : "Enable"))));
  }
}

async function loadAccounts() {
  const table = cEl("accounts-table");
  if (!table) return;
  try {
    const [usersData, meData] = await Promise.all([
      hubApi("/api/hub/users"),
      hubApi("/api/hub/me").catch(() => null),
    ]);
    renderAccounts(usersData.users || [], meData && meData.user);
  } catch (e) { toast(e.message, "error"); }
}

async function createAccount(e) {
  e.preventDefault();
  const box = cEl("account-result");
  box.className = "status-line";
  try {
    const data = await hubApi("/api/hub/users", hubJson("POST", {
      name: cEl("acc-name").value,
      username: cEl("acc-username").value,
      role: cEl("acc-role").value,
      password: cEl("acc-password").value,
    }));
    box.className = "status-line ok";
    box.textContent = data.temporary_password
      ? `✓ Account created. Temporary password: ${data.temporary_password} — share it privately.`
      : "✓ Account created.";
    cEl("account-form").reset();
    loadAccounts();
  } catch (err) {
    box.className = "status-line err";
    box.textContent = "✗ " + err.message;
  }
}

/* ------------------------------------------------------------------ init */
document.addEventListener("DOMContentLoaded", async () => {
  cEl("profile-form").addEventListener("submit", saveProfile);
  cEl("password-form").addEventListener("submit", savePassword);
  if (cEl("settings-form")) cEl("settings-form").addEventListener("submit", saveSettings);
  ["ai", "meta", "telegram"].forEach((kind) => {
    const btn = cEl("test-" + kind);
    if (btn) btn.addEventListener("click", () => runTest(kind));
  });
  if (cEl("account-form")) cEl("account-form").addEventListener("submit", createAccount);

  loadSettings();
  loadAccounts();

  try {
    const me = await hubApi("/api/hub/me");
    conn.me = me;
    document.body.dataset.tgLinked = me.telegram_linked ? "1" : "0";
    const health = cEl("conn-health");
    health.textContent = "";
    const f = me.features || {};
    health.appendChild(healthRow(f.ai_models > 0, "AI models", `${f.ai_models} ready`));
    health.appendChild(healthRow(f.meta, "Meta Ads", f.meta ? "connected" : "not connected"));
    health.appendChild(healthRow(f.telegram, "Telegram", f.telegram ? "token saved" : "no token"));
    health.appendChild(healthRow(f.video_mp4, "MP4 video (ffmpeg)", f.video_mp4 ? "ready" : "missing"));
    health.appendChild(healthRow(f.voiceover, "AI voiceover", f.voiceover ? "ready" : "install edge-tts"));
  } catch (_) { /* ignore */ }
});
