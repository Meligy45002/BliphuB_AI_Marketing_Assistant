/* Dashboard: at-a-glance data. */

function taskPill(status) {
  const labels = { todo: "To do", in_progress: "In progress", blocked: "Blocked", done: "Done" };
  return h("span", { class: `pill pill-${status}` }, labels[status] || status);
}

async function loadDashboard() {
  let data;
  try {
    data = await hubApi("/api/hub/dashboard");
  } catch (e) {
    toast("Could not load the dashboard: " + e.message, "error");
    return;
  }

  const greet = $("#dash-sub");
  if (greet) {
    const open = data.task_counts.open;
    greet.textContent = open
      ? `You have ${open} open task${open === 1 ? "" : "s"} and ${data.unread.messages || 0} unread message${data.unread.messages === 1 ? "" : "s"}.`
      : "You're all caught up. Time to make something great.";
  }

  const tasks = $("#dash-tasks");
  tasks.textContent = "";
  if (!data.tasks.length) {
    tasks.appendChild(h("li", { class: "muted" }, "No open tasks. Nice."));
  }
  for (const t of data.tasks) {
    tasks.appendChild(h("li", {},
      taskPill(t.status),
      h("div", { class: "grow" },
        h("strong", {}, t.title),
        h("small", {}, (t.due ? `Due ${fmtDate(t.due)}` : "No due date")
          + (t.assignee_name ? ` · ${t.assignee_name}` : "")))));
  }

  $("#unread-messages").textContent = data.unread.messages || 0;
  $("#unread-tasks").textContent = data.unread.tasks || 0;
  $("#unread-notifications").textContent = data.unread.notifications || 0;

  const ann = $("#dash-announcements");
  ann.textContent = "";
  $("#announce-count").textContent = String((data.announcements || []).length);
  if (!data.announcements.length) {
    ann.appendChild(h("li", { class: "muted" }, "No announcements yet."));
  }
  for (const a of data.announcements) {
    const item = h("li", {},
      h("div", { class: "grow" },
        h("strong", {}, a.sender_name || "Manager"),
        h("small", {}, `${timeAgo(a.created)} · ${a.body.slice(0, 120)}`)));
    ann.appendChild(item);
  }

  const chats = $("#dash-chats");
  chats.textContent = "";
  if (!data.ai_threads.length) {
    chats.appendChild(h("li", { class: "muted" }, "No AI chats yet."));
  }
  for (const t of data.ai_threads) {
    chats.appendChild(h("li", {},
      h("div", { class: "grow" },
        h("a", { class: "link-quiet", href: `/workspace?thread=${encodeURIComponent(t.id)}` },
          t.title || "New chat"),
        h("small", {}, timeAgo(t.updated)))));
  }

  const health = $("#dash-health");
  health.textContent = "";
  const f = data.features || {};
  health.appendChild(healthRow(f.ai_models > 0, "AI models", f.ai_models ? `${f.ai_models} connected` : "add a key"));
  health.appendChild(healthRow(f.meta, "Meta Ads", f.meta ? "live" : "not connected"));
  health.appendChild(healthRow(f.telegram, "Telegram bot", f.telegram ? "running" : "add a token"));
  health.appendChild(healthRow(f.video_mp4, "MP4 video", f.video_mp4 ? "ready" : "needs ffmpeg"));
  health.appendChild(healthRow(true, "Team chat", "local SQLite"));

  const aiCount = $("#ai-count");
  if (aiCount) aiCount.textContent = `${f.ai_models || 0} models ready`;
}

document.addEventListener("DOMContentLoaded", loadDashboard);
