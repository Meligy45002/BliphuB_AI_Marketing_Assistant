/* Team: conversations, tasks and people. */

const team = {
  threads: [],
  activeId: "",
  activeThread: null,
  messages: [],
  files: [],
  users: [],
  view: "chats",
  taskStatus: "",
  tasks: [],
  busy: false,
  search: "",
};

const TL = {
  todo: "To do", in_progress: "In progress", blocked: "Blocked", done: "Done",
  low: "Low", normal: "Normal", high: "High", urgent: "Urgent",
};

function tEl(id) { return document.getElementById(id); }

/* ------------------------------------------------------------------ views */
function switchView(view) {
  team.view = view;
  document.querySelectorAll("#team-tabs .tab-pill").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
  });
  ["chats", "tasks", "people"].forEach((v) => {
    const section = tEl("view-" + v);
    if (section) section.classList.toggle("hidden", v !== view);
  });
  if (view === "tasks") loadTasks();
  if (view === "people") loadPeople();
  history.replaceState(null, "", "/team" + (view === "chats" ? "" : "#" + view));
}

/* -------------------------------------------------------------- threads */
function renderThreads() {
  const box = tEl("team-threads");
  box.textContent = "";
  const term = team.search.toLowerCase();
  const list = team.threads.filter((t) => !term || (t.title || "").toLowerCase().includes(term)
    || (t.last_message || "").toLowerCase().includes(term));
  if (!list.length) {
    box.appendChild(h("p", { class: "muted pad" }, team.search ? "No matches." : "No conversations yet."));
    return;
  }
  for (const t of list) {
    const isChannel = t.kind === "channel";
    const item = h("button", {
      class: "thread-item" + (t.id === team.activeId ? " active" : ""),
      type: "button",
      onClick: () => openThread(t.id),
    },
      h("strong", {},
        isChannel ? "◍ " : "", t.title || "Direct message",
        t.unread ? h("span", { class: "unread-dot" }) : null),
      h("small", {},
        (t.last_sender ? `${t.last_sender}: ` : "")
        + (t.last_message || (isChannel ? "No messages yet" : "Start the conversation"))
        + (t.last_ts ? ` · ${timeAgo(t.last_ts)}` : "")));
    box.appendChild(item);
  }
}

async function loadThreads() {
  try {
    const data = await hubApi("/api/team/threads");
    team.threads = data.threads || [];
    renderThreads();
  } catch (e) {
    toast("Could not load conversations: " + e.message, "error");
  }
}

function attachmentNode(a) {
  const url = a.url || `/api/team/files/${a.id}`;
  if (a.kind === "image") {
    return h("button", {
      class: "thumb", type: "button", title: a.name,
      onClick: () => openLightbox({ url, kind: "image", name: a.name }),
    }, h("img", { src: url, alt: a.name, loading: "lazy" }));
  }
  if (a.kind === "video") {
    return h("button", {
      class: "thumb video", type: "button", title: a.name,
      onClick: () => openLightbox({ url, kind: "video", name: a.name }),
    }, h("video", { src: `${url}#t=0.3`, preload: "metadata", muted: true, playsinline: true }),
       h("span", { class: "play-badge" }, "▶"));
  }
  return h("a", { href: url, target: "_blank", rel: "noopener" }, `${a.name} (${fmtSize(a.size || 0)})`);
}

function renderMessages() {
  const box = tEl("team-messages");
  box.textContent = "";
  if (!team.activeId) {
    box.appendChild(h("div", { class: "empty" }, "Choose a channel or a colleague to start."));
    return;
  }
  const me = window.HUB_ME || "";
  if (!team.messages.length) {
    box.appendChild(h("div", { class: "empty" }, "No messages yet. Say hello."));
  }
  let lastDay = "";
  for (const m of team.messages) {
    const day = (m.created || "").slice(0, 10);
    if (day && day !== lastDay) {
      lastDay = day;
      box.appendChild(h("div", { class: "day-sep muted" }, fmtDate(m.created)));
    }
    const mine = m.sender_id === me;
    const bubble = h("div", { class: "msg-bubble" }, m.body || "");
    if ((m.attachments || []).length) {
      const files = h("div", { class: "msg-files" });
      m.attachments.forEach((a) => files.appendChild(attachmentNode(a)));
      bubble.appendChild(files);
    }
    box.appendChild(h("div", { class: "msg" + (mine ? " mine" : "") },
      h("div", { class: "msg-avatar" }, initials(m.sender_name || "?")),
      h("div", { class: "msg-body" },
        h("div", { class: "msg-name" },
          m.sender_name || "Colleague",
          m.sender_title ? h("span", { class: "muted" }, `· ${m.sender_title}`) : null),
        bubble,
        h("div", { class: "msg-time" }, timeAgo(m.created)))));
  }
  box.scrollTop = box.scrollHeight;
}

async function openThread(id) {
  try {
    const data = await hubApi(`/api/team/threads/${encodeURIComponent(id)}/messages`);
    team.activeId = id;
    team.activeThread = data.thread;
    team.messages = data.messages || [];
    window.HUB_ME = data.me || window.HUB_ME;
    const title = data.thread.title || "Conversation";
    tEl("chat-title").textContent = title;
    tEl("chat-sub").textContent = data.thread.kind === "channel"
      ? "Company channel"
      : (data.thread.other ? `${data.thread.other.title || data.thread.other.role}` : "Direct message");
    tEl("chat-kind").textContent = data.thread.kind === "channel" ? "Channel" : "DM";
    const canPost = !!data.thread.can_post;
    tEl("team-input").disabled = !canPost;
    tEl("team-send").disabled = !canPost;
    tEl("team-input").placeholder = canPost ? "Write a message…" : "Only managers can post here";
    renderMessages();
    tEl("team-input").focus();
    loadThreads();
  } catch (e) {
    toast(e.message, "error");
  }
}

async function uploadTeamFiles(files) {
  if (!files || !files.length) return;
  const bar = tEl("team-attach");
  bar.classList.remove("hidden");
  bar.appendChild(h("span", { class: "muted" }, "Uploading…"));
  try {
    const data = await hubUpload("/api/team/upload", files);
    team.files = team.files.concat(data.files || []);
    renderTeamAttachments();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    Array.from(bar.querySelectorAll(".muted")).forEach((n) => n.remove());
    bar.classList.toggle("hidden", team.files.length === 0);
  }
}

function renderTeamAttachments() {
  const bar = tEl("team-attach");
  bar.querySelectorAll(".attach-chip").forEach((n) => n.remove());
  team.files.forEach((f) => {
    bar.appendChild(h("span", { class: "attach-chip" },
      f.kind === "image" ? h("img", { src: f.url, alt: f.name }) : null,
      h("span", {}, f.name),
      h("button", {
        type: "button", title: "Remove",
        onClick: () => {
          team.files = team.files.filter((x) => x.id !== f.id);
          renderTeamAttachments();
          bar.classList.toggle("hidden", team.files.length === 0);
        },
      }, "×")));
  });
  bar.classList.toggle("hidden", team.files.length === 0);
}

async function sendTeamMessage() {
  if (!team.activeId || team.busy) return;
  const input = tEl("team-input");
  const body = input.value.trim();
  if (!body && !team.files.length) return;
  team.busy = true;
  tEl("team-send").disabled = true;
  try {
    await hubApi(`/api/team/threads/${encodeURIComponent(team.activeId)}/messages`,
      hubJson("POST", { body, attachments: team.files.map((f) => f.id) }));
    input.value = "";
    autoGrow(input);
    team.files = [];
    renderTeamAttachments();
    await openThread(team.activeId);
    refreshHubStatus();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    team.busy = false;
    tEl("team-send").disabled = false;
    input.focus();
  }
}

/* ---------------------------------------------------------------- tasks */
function renderTasks() {
  const box = tEl("task-list");
  box.textContent = "";
  const open = team.tasks.filter((t) => t.status !== "done").length;
  tEl("task-count").textContent = `${open} open`;
  tEl("task-badge").textContent = String(open);
  if (!team.tasks.length) {
    box.appendChild(h("p", { class: "muted pad" }, "No tasks here."));
    return;
  }
  const me = window.HUB_ME || "";
  for (const t of team.tasks) {
    const isMine = t.assigned_to === me;
    const statusSel = h("select", {
      title: "Update status",
      onChange: (e) => updateTaskStatus(t.id, e.target.value, e.target),
    });
    Object.entries(TL).forEach(([value, label]) => {
      if (["todo", "in_progress", "blocked", "done"].includes(value)) {
        const opt = h("option", { value }, label);
        if (t.status === value) opt.selected = true;
        statusSel.appendChild(opt);
      }
    });
    const actions = h("div", { class: "task-actions" },
      statusSel,
      (window.HUB_IS_MANAGER ? h("button", {
        class: "btn btn-danger-ghost btn-sm", type: "button", title: "Delete",
        onClick: () => deleteTask(t.id),
      }, "×") : null));
    box.appendChild(h("div", { class: "task-item" + (t.status === "done" ? " done" : "") },
      h("div", { class: "task-main" },
        h("strong", {}, t.title),
        t.details ? h("p", {}, t.details) : null,
        h("div", { class: "task-meta" },
          h("span", { class: `pill pill-${t.status}` }, TL[t.status] || t.status),
          h("span", { class: `prio prio-${t.priority}` }, TL[t.priority] || t.priority),
          t.assignee_name ? h("span", {}, `→ ${t.assignee_name}`) : null,
          t.due ? h("span", {}, `due ${fmtDate(t.due)}`) : null,
          h("span", { class: "muted" }, t.id.slice(0, 8)))),
      actions));
    if (!isMine && !window.HUB_IS_MANAGER) statusSel.disabled = true;
  }
}

async function loadTasks() {
  try {
    const status = team.taskStatus ? `?status=${encodeURIComponent(team.taskStatus)}` : "";
    const data = await hubApi("/api/team/tasks" + status);
    team.tasks = data.tasks || [];
    window.HUB_IS_MANAGER = !!data.is_manager;
    renderTasks();
    if (data.is_manager) populateAssignees();
  } catch (e) {
    toast(e.message, "error");
  }
}

async function updateTaskStatus(id, status, select) {
  try {
    await hubApi(`/api/team/tasks/${encodeURIComponent(id)}`, hubJson("PATCH", { status }));
    toast("Task updated", "success");
    loadTasks();
  } catch (e) {
    toast(e.message, "error");
    loadTasks();
  }
}

async function deleteTask(id) {
  if (!confirm("Delete this task?")) return;
  try {
    await hubApi(`/api/team/tasks/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast("Task deleted", "success");
    loadTasks();
  } catch (e) { toast(e.message, "error"); }
}

async function populateAssignees() {
  const select = tEl("task-assignee");
  if (!select || select.dataset.loaded) return;
  try {
    const data = await hubApi("/api/hub/users");
    team.users = data.users || [];
    select.textContent = "";
    for (const u of team.users.filter((u) => u.active)) {
      select.appendChild(h("option", { value: u.id }, `${u.name} — ${u.role}`));
    }
    select.dataset.loaded = "1";
  } catch (_) { /* non-managers don't need it */ }
}

/* --------------------------------------------------------------- people */
async function loadPeople() {
  try {
    const data = await hubApi("/api/team/directory");
    const list = tEl("people-list");
    list.textContent = "";
    tEl("people-count").textContent = String((data.users || []).length);
    if (!data.users || !data.users.length) {
      list.appendChild(h("p", { class: "muted pad" }, "No colleagues yet."));
      return;
    }
    for (const u of data.users) {
      list.appendChild(h("div", { class: "person" },
        h("span", { class: "avatar-sm" }, initials(u.name)),
        h("div", { class: "grow" },
          h("strong", {}, u.name),
          h("small", {}, `${u.title || u.role}${u.telegram_linked ? " · Telegram connected" : ""}`)),
        h("button", {
          class: "btn btn-ghost btn-sm", type: "button",
          onClick: async () => {
            try {
              const res = await hubApi("/api/team/dm", hubJson("POST", { user_id: u.id }));
              switchView("chats");
              await loadThreads();
              openThread(res.thread.id);
            } catch (e) { toast(e.message, "error"); }
          },
        }, "Message")));
    }
  } catch (e) {
    toast(e.message, "error");
  } finally {
    if (window.HUB_IS_MANAGER) loadInvites();
  }
}

async function loadInvites() {
  const box = tEl("invite-list");
  if (!box) return;
  try {
    const data = await hubApi("/api/hub/invites");
    box.textContent = "";
    if (!data.invites || !data.invites.length) {
      box.appendChild(h("p", { class: "muted" }, "No open invites."));
      return;
    }
    for (const inv of data.invites) {
      const url = (data.join_base || "") + inv.code;
      box.appendChild(h("li", {},
        h("div", { class: "grow" },
          h("strong", {}, `${inv.role} invite`),
          h("small", {}, `expires ${fmtDate(inv.expires)}`)),
        h("button", {
          class: "btn btn-ghost btn-sm", type: "button",
          onClick: () => copyText(url),
        }, "Copy link"),
        h("button", {
          class: "btn btn-danger-ghost btn-sm", type: "button",
          onClick: async () => {
            try {
              await hubApi(`/api/hub/invites/${encodeURIComponent(inv.code)}`, { method: "DELETE" });
              loadInvites();
            } catch (e) { toast(e.message, "error"); }
          },
        }, "Revoke")));
    }
  } catch (e) {
    box.textContent = "";
    box.appendChild(h("p", { class: "muted" }, "Could not load invites."));
  }
}

async function createInvite() {
  try {
    const role = tEl("invite-role").value;
    const days = Number(tEl("invite-days").value || 7);
    const data = await hubApi("/api/hub/invites", hubJson("POST", { role, days }));
    const box = tEl("invite-result");
    box.textContent = "";
    box.classList.remove("hidden");
    box.appendChild(h("div", {}, "Send this link to your colleague:"));
    box.appendChild(h("div", {}, h("code", {}, data.invite.join_url)));
    box.appendChild(h("div", { class: "copy-row" },
      h("button", {
        class: "btn btn-teal btn-sm", type: "button",
        onClick: () => copyText(data.invite.join_url),
      }, "Copy link")));
    loadInvites();
  } catch (e) {
    toast(e.message, "error");
  }
}

/* ------------------------------------------------------------------ init */
document.addEventListener("DOMContentLoaded", () => {
  window.HUB_ME = window.HUB_ME || "";
  window.HUB_IS_MANAGER = !!document.getElementById("new-channel");
  const hash = (location.hash || "").replace("#", "");
  if (["tasks", "people"].includes(hash)) switchView(hash);

  document.querySelectorAll("#team-tabs .tab-pill").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  tEl("thread-search").addEventListener("input", (e) => {
    team.search = e.target.value;
    renderThreads();
  });

  const fileInput = tEl("team-file");
  fileInput.addEventListener("change", (e) => {
    uploadTeamFiles(e.target.files);
    e.target.value = "";
  });
  const input = tEl("team-input");
  input.addEventListener("input", () => autoGrow(input));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendTeamMessage();
    }
  });
  tEl("team-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendTeamMessage();
  });

  const newChannel = tEl("new-channel");
  if (newChannel) {
    newChannel.addEventListener("click", async () => {
      const name = prompt("Channel name (e.g. Design team)");
      if (!name) return;
      const memberPosts = confirm("Should employees be able to post in this channel? (Cancel = managers only)");
      try {
        await hubApi("/api/team/channels", hubJson("POST",
          { name, allow_member_posts: memberPosts }));
        toast("Channel created", "success");
        await loadThreads();
      } catch (e) { toast(e.message, "error"); }
    });
  }

  document.querySelectorAll("#task-filters .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("#task-filters .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      team.taskStatus = chip.dataset.status || "";
      loadTasks();
    });
  });

  const taskForm = tEl("task-form");
  if (taskForm) {
    taskForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await hubApi("/api/team/tasks", hubJson("POST", {
          title: tEl("task-title").value,
          details: tEl("task-details").value,
          assigned_to: tEl("task-assignee").value,
          priority: tEl("task-priority").value,
          due: tEl("task-due").value,
        }));
        taskForm.reset();
        toast("Task assigned", "success");
        loadTasks();
      } catch (err) { toast(err.message, "error"); }
    });
  }

  const inviteBtn = tEl("invite-btn");
  if (inviteBtn) inviteBtn.addEventListener("click", createInvite);

  loadThreads();
  // Light polling so new messages appear without manual refresh.
  window.setInterval(() => {
    if (document.hidden) return;
    if (team.view === "chats") loadThreads();
    if (team.view === "tasks") loadTasks();
  }, 30000);
});
