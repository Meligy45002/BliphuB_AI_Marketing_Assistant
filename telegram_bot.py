"""
Free Telegram bot for the BliphuB company hub
=============================================
Uses Telegram's free Bot API with long polling (no public URL, no server,
no paid service). Employees link their Telegram once from Connections, then
can use the same AI workspace from their phone:

  /design a poster for a coffee shop offer   -> image
  /video 15% off on all coffee this week     -> promo video with voiceover
  /best  marketing plan for next quarter     -> AI council
  /ads   why is my CPC rising?               -> live Meta Ads advice
  /tasks /done <id>                          -> see / finish tasks
  anything else                              -> best model answers

Only linked, active company accounts can use the bot. Unknown chats get
instructions to link their account.

Start it with:  python app.py   (after setting TELEGRAM_BOT_TOKEN in .env
or in Connections). The bot token needs a restart to reconnect.
"""

import logging
import os
import threading
import time
import traceback
from collections import defaultdict, deque

import requests

import company
import providers

log = logging.getLogger("bliphub.telegram")

API = "https://api.telegram.org/bot{token}/{method}"
FILE_API = "https://api.telegram.org/file/bot{token}/{file_path}"

_state = {
    "thread": None, "token": None, "running": False, "error": "",
    "username": "", "started": 0, "last_update": 0,
}
_stop_events = []
_rate = defaultdict(deque)
_rate_lock = threading.Lock()
RATE_MAX = 12
RATE_WINDOW = 60


def token():
    return providers.env("TELEGRAM_BOT_TOKEN")


def configured():
    return bool(token())


def app_url():
    return providers.env("APP_URL", "http://127.0.0.1:5000").rstrip("/")


def status():
    t = token()
    return {
        "configured": bool(t),
        "running": bool(_state["running"]) and _state["token"] == t,
        "username": _state["username"] if _state["token"] == t else providers.env("TELEGRAM_BOT_USERNAME"),
        "error": _state["error"] if _state["token"] == t else "",
        "started": _state["started"] if _state["token"] == t else 0,
        "app_url": app_url(),
    }


# -------------------------------------------------------------------- API
def _call(method, payload=None, timeout=40, files=None, token_override=None):
    tok = token_override or token()
    if not tok:
        raise RuntimeError("Telegram bot token is not configured.")
    url = API.format(token=tok, method=method)
    try:
        if files:
            r = requests.post(url, data=payload or {}, files=files, timeout=timeout)
        else:
            r = requests.post(url, json=payload or {}, timeout=timeout)
    except requests.RequestException as e:
        raise RuntimeError(f"Telegram network error: {e.__class__.__name__}")
    try:
        data = r.json()
    except Exception:
        raise RuntimeError(f"Telegram returned HTTP {r.status_code}")
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description', 'request failed')}")
    return data.get("result")


def send_message(chat_id, text, token_override=None):
    text = str(text or "").strip()
    if not text:
        return
    chunks = []
    while len(text) > 3900:
        cut = text.rfind("\n", 0, 3900)
        if cut < 1500:
            cut = 3900
        chunks.append(text[:cut])
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    for chunk in chunks:
        try:
            _call("sendMessage", {"chat_id": chat_id, "text": chunk,
                                  "disable_web_page_preview": True}, token_override=token_override)
        except Exception as e:
            log.warning("Telegram sendMessage failed: %s", e)
            return


def _send_file(chat_id, path, kind, caption=""):
    if not path or not os.path.isfile(path):
        return
    size = os.path.getsize(path)
    if size > 48 * 1024 * 1024:
        send_message(chat_id, "The file is larger than Telegram's 48 MB bot limit. Open it in the web app.")
        return
    ext = os.path.splitext(path)[1].lower()
    try:
        with open(path, "rb") as fh:
            if kind == "video" or ext in (".mp4", ".mov", ".m4v"):
                _call("sendVideo", {"chat_id": chat_id, "caption": caption[:900],
                                    "supports_streaming": True},
                      files={"video": (os.path.basename(path), fh)}, timeout=120)
            elif ext == ".webp":
                _call("sendAnimation", {"chat_id": chat_id, "caption": caption[:900]},
                      files={"animation": (os.path.basename(path), fh)}, timeout=120)
            elif kind == "image" or ext in (".png", ".jpg", ".jpeg"):
                if size <= 9 * 1024 * 1024:
                    _call("sendPhoto", {"chat_id": chat_id}, files={"photo": (os.path.basename(path), fh)})
                else:
                    _call("sendDocument", {"chat_id": chat_id},
                          files={"document": (os.path.basename(path), fh)}, timeout=120)
            else:
                _call("sendDocument", {"chat_id": chat_id},
                      files={"document": (os.path.basename(path), fh)}, timeout=120)
    except Exception as e:
        log.warning("Telegram send file failed: %s", e)
        # Fallback: try as document
        try:
            with open(path, "rb") as fh:
                _call("sendDocument", {"chat_id": chat_id},
                      files={"document": (os.path.basename(path), fh)}, timeout=120)
        except Exception as e2:
            log.warning("Telegram sendDocument failed too: %s", e2)
            send_message(chat_id, "I created the file but Telegram could not deliver it. "
                                  "Open the AI Workspace in the web app to download it.")


def notify_user(user_id, text):
    """Push a message to a user's linked Telegram (called by company.set_notifier)."""
    if not configured():
        return
    try:
        user = company.get_user(user_id)
        if not user or not user.get("telegram_id"):
            return
        chat_id = user["telegram_id"]

        def _send():
            send_message(chat_id, text)

        threading.Thread(target=_send, daemon=True).start()
    except Exception:
        pass


# -------------------------------------------------------------- rate limit
def _limited(chat_id):
    now = time.time()
    with _rate_lock:
        q = _rate[chat_id]
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_MAX:
            return True
        q.append(now)
        return False


# ----------------------------------------------------------------- helpers
def _download_file(file_id, token_override):
    info = _call("getFile", {"file_id": file_id}, token_override=token_override)
    file_path = info.get("file_path") or ""
    if not file_path:
        raise RuntimeError("Telegram did not return a file path.")
    url = FILE_API.format(token=token_override or token(), file_path=file_path)
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    return r.content, os.path.splitext(file_path)[1].lower() or ".jpg"


def _extract_attachment(message, token_override, user):
    """Download a photo or media document from a Telegram message -> AI file id."""
    import ai_workspace
    file_id, name, ext = None, "", ""
    if message.get("photo"):
        photo = sorted(message["photo"], key=lambda p: p.get("file_size", 0))[-1]
        file_id, name, ext = photo.get("file_id"), "telegram_photo.jpg", ".jpg"
    elif message.get("document"):
        doc = message["document"]
        mime = (doc.get("mime_type") or "").lower()
        fname = doc.get("file_name") or "telegram_file"
        dext = os.path.splitext(fname)[1].lower()
        if mime.startswith("image/") or mime.startswith("video/") or dext in (".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".webm"):
            file_id, name, ext = doc.get("file_id"), fname, dext or (".jpg" if mime.startswith("image/") else ".mp4")
    if not file_id:
        return None
    if message.get("document") and (message["document"].get("file_size") or 0) > 19 * 1024 * 1024:
        raise ValueError("That file is larger than Telegram's 20 MB download limit. Use the web app instead.")
    data, real_ext = _download_file(file_id, token_override)
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".webm"):
        ext = real_ext
    rec = ai_workspace.save_bytes(user["id"], data, ext, name)
    return rec["id"]


def _link_text():
    return ("🔒 This is a private assistant for BliphuB employees.\n\n"
            "To connect your account:\n"
            f"1. Sign in to the company hub: {app_url()}/connections\n"
            "2. Press “Get Telegram link code”.\n"
            "3. Send me: /link YOUR-CODE\n\n"
            "Managers can create your account from Connections → Company.")


def _link_account(chat_id, code):
    uid = company.consume_link_code(code)
    if not uid:
        send_message(chat_id, "That code is invalid or expired. Get a new one from Connections → Telegram "
                              "(codes are valid for 20 minutes).")
        return None
    user = company.get_user(uid)
    if not user or not user["active"]:
        send_message(chat_id, "That account is not active. Contact your manager.")
        return None
    company.set_telegram_id(uid, str(chat_id))
    send_message(chat_id, f"✅ Connected to BliphuB as {user['name']} ({user['role'].title()}).\n\n"
                          "Send me anything: a question, a strategy request, or use:\n"
                          "/design <description> — create a design\n"
                          "/video <description> — create a promo video\n"
                          "/best <question> — ask several AI models\n"
                          "/ads <question> — live Meta Ads advice\n/tasks — your tasks\n/help — all commands")
    return company.get_user(uid)


def _tasks_text(user):
    tasks = company.list_tasks(user["id"], is_manager=user["is_manager"])
    open_tasks = [t for t in tasks if t["status"] != "done"]
    if not open_tasks:
        return "✅ You have no open tasks."
    lines = ["📋 Your open tasks:"]
    for t in open_tasks[:12]:
        due = f" · due {t['due']}" if t.get("due") else ""
        owner = f" → {t['assignee_name']}" if user["is_manager"] and t.get("assignee_name") != user["name"] else ""
        lines.append(f"• [{t['status'].replace('_', ' ')}] {t['title']}{owner}{due}\n   id: {t['id'][:8]}")
    lines.append("\nMark one done with: /done <id>")
    return "\n".join(lines)


# --------------------------------------------------------------- commands
def _handle_message(message, token_override, bot_username=""):
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    text = (message.get("text") or message.get("caption") or "").strip()
    user = company.get_user_by_telegram(chat_id)

    # Linking works before the account is linked.
    low = text.lower()
    if low.startswith("/start") or low.startswith("/link"):
        parts = text.split(maxsplit=1)
        code = parts[1].strip() if len(parts) > 1 else ""
        if code:
            _link_account(chat_id, code)
        else:
            send_message(chat_id, "👋 Welcome to the BliphuB company assistant.\n\n" + _link_text())
        return
    if low.startswith("/id"):
        send_message(chat_id, f"Your Telegram chat id is {chat_id}.")
        return
    if low.startswith("/help"):
        send_message(chat_id,
                     "BliphuB AI assistant commands:\n\n"
                     "• Just type a question for strategy, copy, analysis or anything work-related.\n"
                     "• /design <description> — create a design (attach a photo to edit it)\n"
                     "• /video <description> — create a 9:16 promo video with voiceover\n"
                     "• /best <question> — ask several AI models and merge the best answer\n"
                     "• /ads <question> — Meta Ads advice using live account data\n"
                     "• /text <question> — force a plain text answer\n"
                     "• /tasks — your open tasks; /done <id> to complete one\n"
                     "• /new — start a fresh AI conversation\n"
                     "• /unlink — disconnect this Telegram from your account")
        return
    if user is None:
        send_message(chat_id, _link_text() if not low.startswith("/") or low.startswith("/whoami")
                     else "Please link your account first.\n\n" + _link_text())
        return
    if low.startswith("/unlink"):
        company.set_telegram_id(user["id"], "")
        send_message(chat_id, "Disconnected. Send /link CODE any time to reconnect.")
        return
    if low.startswith("/whoami"):
        send_message(chat_id, f"Connected as {user['name']} · {user['role'].title()}"
                              + (f" · {user['title']}" if user.get("title") else ""))
        return
    if _limited(chat_id):
        send_message(chat_id, "You're sending messages very fast. Please wait a minute and try again.")
        return
    if low.startswith("/tasks"):
        send_message(chat_id, _tasks_text(user))
        return
    if low.startswith("/done"):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            send_message(chat_id, "Usage: /done <task id, first 8 characters>")
            return
        prefix = parts[1].strip().lower()
        match = None
        for t in company.list_tasks(user["id"], is_manager=user["is_manager"]):
            if t["id"].lower().startswith(prefix) or t["id"][:8].lower() == prefix:
                match = t
                break
        if not match:
            send_message(chat_id, "I couldn't find that task. Send /tasks to see the ids.")
            return
        try:
            company.update_task(match["id"], user["id"], user["is_manager"], status="done")
            send_message(chat_id, f"✅ Marked done: {match['title']}")
        except Exception as e:
            send_message(chat_id, f"Could not update the task: {e}")
        return
    if low.startswith("/new"):
        company.create_ai_thread(user["id"], "Telegram")
        send_message(chat_id, "Started a fresh conversation. What do you need?")
        return
    if low.startswith("/start"):
        send_message(chat_id, "You're already connected as " + user["name"] + ". Send a message to begin.")
        return

    import ai_workspace
    try:
        attachment_ids = []
        try:
            fid = _extract_attachment(message, token_override, user)
            if fid:
                attachment_ids.append(fid)
        except Exception as e:
            send_message(chat_id, f"I couldn't download that attachment: {e}")
        if not text and not attachment_ids:
            send_message(chat_id, "Send me text, a photo, /design, /video or /help.")
            return
        thread = ai_workspace.telegram_thread(user["id"])
        aspect = "portrait" if (low.startswith("/video") or low.startswith("/reel")) else "square"
        send_message(chat_id, "⏳ On it…" if (low.startswith("/design") or low.startswith("/image")
                                                or low.startswith("/img")) else
                     ("🎬 Creating your video — this can take a minute…" if aspect == "portrait" and
                      (low.startswith("/video") or low.startswith("/reel") or "video" in low or "reel" in low)
                      else "⏳ Thinking…"))
        result = ai_workspace.handle(user, text, mode="auto", thread_id=thread["id"],
                                     attachment_ids=attachment_ids, aspect=aspect, channel="telegram")
        msg = result["message"]
        send_message(chat_id, msg.get("content", ""))
        for att in msg.get("attachments") or []:
            rec = company.get_ai_file(att.get("id"))
            if rec:
                _send_file(chat_id, ai_workspace.ai_file_path(rec), rec["kind"], "Created with BliphuB AI")
    except Exception as e:
        log.error("Telegram handler error: %s\n%s", e, traceback.format_exc())
        send_message(chat_id, "Sorry, something went wrong while handling that. Please try again.")


# ------------------------------------------------------------------ loop
def _poll_loop(stop_event, tok):
    offset = 0
    _state.update({"running": True, "error": "", "started": int(time.time()), "token": tok})
    bot_username = ""
    try:
        me = _call("getMe", timeout=20, token_override=tok)
        bot_username = me.get("username", "")
        _state["username"] = bot_username
        try:
            providers.update_env({"TELEGRAM_BOT_USERNAME": bot_username})
        except Exception:
            pass
    except Exception as e:
        if _state.get("token") == tok:
            _state["error"] = str(e)
        log.warning("Telegram getMe failed: %s", e)
        if _state.get("token") == tok:
            _state["running"] = False
        return
    log.info("Telegram bot @%s started", bot_username)
    while not stop_event.is_set():
        try:
            payload = {"offset": offset, "timeout": 25, "allowed_updates": ["message"]}
            url = API.format(token=tok, method="getUpdates")
            r = requests.post(url, json=payload, timeout=40)
            data = r.json()
            if not data.get("ok"):
                desc = str(data.get("description") or "")
                _state["error"] = desc or "getUpdates failed"
                if "terminated by other" in desc.lower() or data.get("error_code") == 409:
                    _state["error"] = "Another bot instance is polling with this token (webhook or second app)."
                    time.sleep(5)
                else:
                    time.sleep(3)
                continue
            _state["error"] = ""
            for update in data.get("result") or []:
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                _state["last_update"] = int(time.time())
                message = update.get("message")
                if not message:
                    continue
                threading.Thread(target=_safe_handle, args=(message, tok, bot_username),
                                 daemon=True).start()
        except Exception as e:
            _state["error"] = f"{e.__class__.__name__}: {e}"[:200]
            time.sleep(3)
    if _state.get("token") == tok:
        _state["running"] = False
    log.info("Telegram bot stopped")


def _safe_handle(message, tok, bot_username):
    try:
        _handle_message(message, tok, bot_username)
    except Exception as e:
        log.error("Telegram update error: %s\n%s", e, traceback.format_exc())


def start_bot():
    """Start polling if a token is configured. Safe to call more than once."""
    try:
        company.set_notifier(notify_user)
    except Exception:
        pass
    tok = token()
    if not tok:
        return False
    if _state["thread"] and _state["thread"].is_alive() and _state["token"] == tok:
        return True
    # Stop an old polling loop (e.g. token changed).
    for ev in list(_stop_events):
        ev.set()
    stop_event = threading.Event()
    _stop_events.clear()
    _stop_events.append(stop_event)
    _state["token"] = tok
    _state["error"] = ""
    thread = threading.Thread(target=_poll_loop, args=(stop_event, tok),
                              name="telegram-bot", daemon=True)
    _state["thread"] = thread
    thread.start()
    return True


def reload_bot():
    """After the token changes: reconnect with the new token (no app restart needed)."""
    for ev in list(_stop_events):
        ev.set()
    _state["thread"] = None
    if token():
        time.sleep(0.5)
        return start_bot()
    return False


def test_connection():
    if not token():
        raise RuntimeError("Add a Telegram bot token first (from @BotFather).")
    me = _call("getMe", timeout=15)
    username = me.get("username", "")
    _state["username"] = username
    return {"ok": True, "username": username, "name": me.get("first_name", ""),
            "id": me.get("id")}
