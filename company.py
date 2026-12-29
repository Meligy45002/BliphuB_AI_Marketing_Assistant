"""
BliphuB company store (SQLite)
==============================
Everything the internal hub needs that is *not* a client project:

  * employees & managers (accounts, roles, invites)
  * direct messages and company channels (announcements / general)
  * tasks assigned by managers to employees
  * notifications (used for the bell + Telegram pushes)
  * AI workspace chats and generated files

A single SQLite file (`data/company.db`) keeps the app dependency-free and
easy to back up. WAL mode + a process lock make it safe with Flask's threads
and the Telegram bot running in the background.
"""

import hashlib
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "company.db")
TEAM_FILES_DIR = os.path.join(DATA_DIR, "team_files")
AI_FILES_DIR = os.path.join(DATA_DIR, "ai_files")

ROLES = ("owner", "manager", "employee")
TASK_STATUSES = ("todo", "in_progress", "blocked", "done")
PRIORITIES = ("low", "normal", "high", "urgent")

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_lock = threading.RLock()
_notifier = None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id():
    return uuid.uuid4().hex[:16]


@contextmanager
def db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _rows(rows):
    return [dict(r) for r in rows]


def init_db():
    os.makedirs(TEAM_FILES_DIR, exist_ok=True)
    os.makedirs(AI_FILES_DIR, exist_ok=True)
    with _lock, db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                email TEXT DEFAULT '',
                name TEXT NOT NULL,
                title TEXT DEFAULT '',
                role TEXT NOT NULL DEFAULT 'employee',
                password_hash TEXT NOT NULL,
                telegram_id TEXT DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created TEXT NOT NULL,
                last_seen TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS invites (
                code TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created TEXT NOT NULL,
                expires TEXT NOT NULL,
                used_by TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS link_codes (
                code TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires TEXT NOT NULL,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS threads (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                title TEXT DEFAULT '',
                created_by TEXT DEFAULT '',
                created TEXT NOT NULL,
                allow_member_posts INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS thread_members (
                thread_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                last_read TEXT DEFAULT '',
                PRIMARY KEY (thread_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                body TEXT NOT NULL,
                attachments TEXT NOT NULL DEFAULT '[]',
                created TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, created);
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                details TEXT DEFAULT '',
                assigned_to TEXT NOT NULL,
                assigned_by TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'todo',
                priority TEXT NOT NULL DEFAULT 'normal',
                due TEXT DEFAULT '',
                created TEXT NOT NULL,
                updated TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_assignee ON tasks(assigned_to, status);
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'info',
                text TEXT NOT NULL,
                link TEXT DEFAULT '',
                read INTEGER NOT NULL DEFAULT 0,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ai_threads (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT 'New chat',
                created TEXT NOT NULL,
                updated TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_threads_user ON ai_threads(user_id, updated);
            CREATE TABLE IF NOT EXISTS ai_messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                provider TEXT DEFAULT '',
                model TEXT DEFAULT '',
                task TEXT DEFAULT '',
                attachments TEXT NOT NULL DEFAULT '[]',
                created TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_messages_thread ON ai_messages(thread_id, created);
            CREATE TABLE IF NOT EXISTS ai_files (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS team_files (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                created TEXT NOT NULL
            );
            """
        )
        # Default channels: company announcements (managers only) + general.
        for tid, title, allow in (("channel-company", "Company announcements", 0),
                                  ("channel-general", "General", 1)):
            conn.execute(
                "INSERT OR IGNORE INTO threads (id, kind, title, created, allow_member_posts) "
                "VALUES (?, 'channel', ?, ?, ?)", (tid, title, _now(), allow))
    return True


def set_notifier(fn):
    """telegram_bot registers a function(user_id, text) here for push messages."""
    global _notifier
    _notifier = fn


def _notify(user_ids, text):
    fn = _notifier
    if not fn:
        return
    for uid in set(user_ids):
        try:
            fn(uid, text)
        except Exception:
            pass


# ------------------------------------------------------------------ users
def create_user(name, username, password_hash, role="employee", email="", title=""):
    name = (name or "").strip()[:80]
    username = (username or "").strip().lower()[:32]
    if not name:
        raise ValueError("Name is required.")
    if not re.match(r"^[a-z0-9_.-]{3,32}$", username):
        raise ValueError("Username must be 3-32 characters (letters, numbers, dot, dash, underscore).")
    if role not in ROLES:
        raise ValueError("Invalid role.")
    uid = new_id()
    with _lock, db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise ValueError("That username is already taken.")
        conn.execute(
            "INSERT INTO users (id, username, email, name, title, role, password_hash, created) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (uid, username, (email or "").strip()[:120], name, (title or "").strip()[:80],
             role, password_hash, _now()))
        # Existing channels start read for a new member.
        for ch in conn.execute("SELECT id FROM threads WHERE kind='channel'").fetchall():
            conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                         "VALUES (?,?,'')", (ch["id"], uid))
    return get_user(uid)


def get_user(uid):
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return _safe_user(row) if row else None


def get_user_by_login(login):
    login = (login or "").strip().lower()
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE lower(username)=? OR lower(email)=?",
                           (login, login)).fetchone()
    return dict(row) if row else None


def get_user_by_telegram(telegram_id):
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE telegram_id=? AND active=1",
                           (str(telegram_id),)).fetchone()
    return dict(row) if row else None


def list_users(include_inactive=True):
    sql = "SELECT * FROM users" + ("" if include_inactive else " WHERE active=1")
    with db() as conn:
        rows = _rows(conn.execute(sql + " ORDER BY role, name").fetchall())
    return [_safe_user(r) for r in rows]


def _safe_user(row):
    user = dict(row)
    user.pop("password_hash", None)
    user["active"] = bool(user.get("active"))
    user["is_manager"] = user.get("role") in ("owner", "manager")
    user["telegram_linked"] = bool(user.get("telegram_id"))
    return user


def count_users():
    with db() as conn:
        return conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]


def count_owners():
    with db() as conn:
        return conn.execute("SELECT COUNT(*) c FROM users WHERE role='owner' AND active=1").fetchone()["c"]


def update_password_hash(uid, password_hash):
    with _lock, db() as conn:
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (password_hash, uid))


def update_profile(uid, name=None, email=None, title=None):
    sets, args = [], []
    if name is not None and not str(name).strip():
        raise ValueError("Name cannot be empty.")
    for col, val in (("name", name), ("email", email), ("title", title)):
        if val is not None:
            sets.append(f"{col}=?")
            args.append(str(val).strip()[:120])
    if not sets:
        return get_user(uid)
    args.append(uid)
    with _lock, db() as conn:
        conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", args)
    return get_user(uid)


def set_user_active(uid, active, actor_id=None):
    if actor_id and uid == actor_id and not active:
        raise ValueError("You cannot deactivate your own account.")
    user = get_user(uid)
    if not user:
        raise ValueError("User not found.")
    if not active and user["role"] == "owner" and count_owners() <= 1:
        raise ValueError("The last owner cannot be deactivated.")
    with _lock, db() as conn:
        conn.execute("UPDATE users SET active=? WHERE id=?", (1 if active else 0, uid))
    return get_user(uid)


def set_user_role(uid, role):
    if role not in ROLES:
        raise ValueError("Invalid role.")
    user = get_user(uid)
    if not user:
        raise ValueError("User not found.")
    if user["role"] == "owner" and role != "owner" and count_owners() <= 1:
        raise ValueError("At least one owner is required.")
    with _lock, db() as conn:
        conn.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
    return get_user(uid)


def set_telegram_id(uid, telegram_id):
    telegram_id = str(telegram_id or "").strip()
    with _lock, db() as conn:
        if telegram_id:
            conn.execute("UPDATE users SET telegram_id='' WHERE telegram_id=?", (telegram_id,))
        conn.execute("UPDATE users SET telegram_id=? WHERE id=?", (telegram_id, uid))
    return get_user(uid)


def touch(uid):
    with _lock, db() as conn:
        conn.execute("UPDATE users SET last_seen=? WHERE id=?", (_now(), uid))


# ---------------------------------------------------------------- invites
def create_invite(role, created_by, days=7):
    if role not in ("manager", "employee"):
        raise ValueError("Invites can only create managers or employees.")
    code = "-".join("".join(__import__("random").choices("ABCDEFGHJKLMNPQRSTUVWXYZ23456789", k=4))
                    for _ in range(2))
    now = datetime.now(timezone.utc)
    with _lock, db() as conn:
        conn.execute("INSERT INTO invites (code, role, created_by, created, expires) VALUES (?,?,?,?,?)",
                     (code, role, created_by, now.isoformat(timespec="seconds"),
                      (now + timedelta(days=days)).isoformat(timespec="seconds")))
    return get_invite(code)


def get_invite(code):
    with db() as conn:
        row = conn.execute("SELECT * FROM invites WHERE code=?", ((code or "").strip().upper(),)).fetchone()
    if not row:
        return None
    invite = dict(row)
    invite["expired"] = invite["expires"] < _now()
    invite["usable"] = not invite["expired"] and not invite["used_by"]
    return invite


def list_invites():
    with db() as conn:
        rows = _rows(conn.execute("SELECT * FROM invites ORDER BY created DESC LIMIT 50").fetchall())
    for inv in rows:
        inv["expired"] = inv["expires"] < _now()
        inv["usable"] = not inv["expired"] and not inv["used_by"]
        if inv["created_by"]:
            u = get_user(inv["created_by"])
            inv["created_by_name"] = u["name"] if u else ""
        else:
            inv["created_by_name"] = ""
    return rows


def consume_invite(code, uid):
    with _lock, db() as conn:
        inv = conn.execute("SELECT * FROM invites WHERE code=?", ((code or "").strip().upper(),)).fetchone()
        if not inv:
            raise ValueError("Invite not found.")
        if inv["used_by"]:
            raise ValueError("This invite was already used.")
        if inv["expires"] < _now():
            raise ValueError("This invite has expired. Ask a manager for a new one.")
        conn.execute("UPDATE invites SET used_by=? WHERE code=?", (uid, inv["code"]))
        return dict(inv)


def delete_invite(code):
    with _lock, db() as conn:
        conn.execute("DELETE FROM invites WHERE code=? AND used_by=''",
                     ((code or "").strip().upper(),))
        return conn.total_changes > 0


# ------------------------------------------------------ telegram link codes
def create_link_code(uid):
    code = "".join(__import__("random").choices("0123456789", k=6))
    expires = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat(timespec="seconds")
    with _lock, db() as conn:
        conn.execute("DELETE FROM link_codes WHERE expires < ?", (_now(),))
        conn.execute("INSERT INTO link_codes (code, user_id, expires, created) VALUES (?,?,?,?)",
                     (code, uid, expires, _now()))
    return {"code": code, "expires": expires}


def consume_link_code(code):
    code = (code or "").strip()
    with _lock, db() as conn:
        row = conn.execute("SELECT * FROM link_codes WHERE code=?", (code,)).fetchone()
        if not row:
            return None
        if row["expires"] < _now():
            conn.execute("DELETE FROM link_codes WHERE code=?", (code,))
            return None
        conn.execute("DELETE FROM link_codes WHERE code=?", (code,))
        return row["user_id"]


# ---------------------------------------------------------------- threads
def _thread_members(conn, thread_id):
    return [r["user_id"] for r in conn.execute(
        "SELECT user_id FROM thread_members WHERE thread_id=?", (thread_id,)).fetchall()]


def _ensure_channel_membership(conn, uid):
    now = _now()
    for ch in conn.execute("SELECT id FROM threads WHERE kind='channel'").fetchall():
        conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                     "VALUES (?,?,?)", (ch["id"], uid, now))


def get_or_create_dm(a, b):
    if a == b:
        raise ValueError("You cannot message yourself.")
    key = "dm-" + hashlib.sha1("|".join(sorted([a, b])).encode()).hexdigest()[:20]
    with _lock, db() as conn:
        row = conn.execute("SELECT * FROM threads WHERE id=?", (key,)).fetchone()
        if not row:
            conn.execute("INSERT INTO threads (id, kind, title, created, allow_member_posts) "
                         "VALUES (?, 'dm', '', ?, 1)", (key, _now()))
            for uid in (a, b):
                conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                             "VALUES (?,?, '')", (key, uid))
        else:
            for uid in (a, b):
                conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                             "VALUES (?,?, '')", (key, uid))
    return get_thread(key)


def get_thread(thread_id):
    with db() as conn:
        row = conn.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
        if not row:
            return None
        t = dict(row)
        t["members"] = _thread_members(conn, thread_id)
    return t


def create_channel(name, created_by, allow_member_posts=True):
    name = (name or "").strip()[:60]
    if len(name) < 2:
        raise ValueError("Give the channel a name.")
    tid = "channel-" + new_id()
    with _lock, db() as conn:
        conn.execute("INSERT INTO threads (id, kind, title, created_by, created, allow_member_posts) "
                     "VALUES (?, 'channel', ?, ?, ?, ?)",
                     (tid, name, created_by, _now(), 1 if allow_member_posts else 0))
        for u in conn.execute("SELECT id FROM users WHERE active=1").fetchall():
            conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                         "VALUES (?,?,?)", (tid, u["id"], _now()))
    return get_thread(tid)


def can_post(thread, user):
    if thread["kind"] == "channel":
        return bool(thread["allow_member_posts"]) or user.get("role") in ("owner", "manager")
    return user["id"] in thread.get("members", [])


def _thread_summary(conn, t, uid):
    last = conn.execute(
        "SELECT m.*, u.name sender_name FROM messages m LEFT JOIN users u ON u.id=m.sender_id "
        "WHERE m.thread_id=? ORDER BY m.created DESC LIMIT 1", (t["id"],)).fetchone()
    member = conn.execute("SELECT last_read FROM thread_members WHERE thread_id=? AND user_id=?",
                          (t["id"], uid)).fetchone()
    last_read = member["last_read"] if member and member["last_read"] else ""
    unread = conn.execute(
        "SELECT COUNT(*) c FROM messages WHERE thread_id=? AND sender_id<>? AND created>?",
        (t["id"], uid, last_read)).fetchone()["c"]
    out = dict(t)
    out.update({
        "last_message": last["body"][:160] if last else "",
        "last_sender": last["sender_name"] if last else "",
        "last_ts": last["created"] if last else t.get("created", ""),
        "unread": unread,
    })
    if t["kind"] == "dm":
        other = next((m for m in t.get("members", []) if m != uid), "")
        other_user = conn.execute("SELECT id, name, role, title FROM users WHERE id=?", (other,)).fetchone()
        out["other"] = dict(other_user) if other_user else None
        out["title"] = out["other"]["name"] if out.get("other") else "Direct message"
    return out


def list_threads(uid):
    with _lock, db() as conn:
        _ensure_channel_membership(conn, uid)
        rows = conn.execute(
            "SELECT t.* FROM threads t JOIN thread_members tm ON tm.thread_id=t.id "
            "WHERE tm.user_id=? ORDER BY t.kind='channel' DESC, t.created ASC", (uid,)).fetchall()
        out = [_thread_summary(conn, dict(t), uid) for t in rows]
    # newest activity first, but keep channels above DMs
    channels = [t for t in out if t["kind"] == "channel"]
    dms = [t for t in out if t["kind"] == "dm"]
    channels.sort(key=lambda x: x["created"])
    dms.sort(key=lambda x: x.get("last_ts") or "", reverse=True)
    return channels + dms


def thread_messages(thread_id, uid, limit=100):
    thread = get_thread(thread_id)
    if not thread:
        raise ValueError("Conversation not found.")
    if uid not in thread.get("members", []) and thread["kind"] != "channel":
        raise PermissionError("You are not part of this conversation.")
    with _lock, db() as conn:
        _ensure_channel_membership(conn, uid)
        rows = _rows(conn.execute(
            "SELECT m.*, u.name sender_name, u.role sender_role, u.title sender_title "
            "FROM messages m LEFT JOIN users u ON u.id=m.sender_id "
            "WHERE m.thread_id=? ORDER BY m.created ASC LIMIT ?",
            (thread_id, int(limit))).fetchall())
        conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                     "VALUES (?,?, '')", (thread_id, uid))
        conn.execute("UPDATE thread_members SET last_read=? WHERE thread_id=? AND user_id=?",
                     (_now(), thread_id, uid))
    for m in rows:
        try:
            m["attachments"] = json.loads(m.get("attachments") or "[]")
        except Exception:
            m["attachments"] = []
    return thread, rows


def mark_read(thread_id, uid):
    with _lock, db() as conn:
        conn.execute("INSERT OR IGNORE INTO thread_members (thread_id, user_id, last_read) "
                     "VALUES (?,?, '')", (thread_id, uid))
        conn.execute("UPDATE thread_members SET last_read=? WHERE thread_id=? AND user_id=?",
                     (_now(), thread_id, uid))


def post_message(thread_id, uid, body, attachments=None):
    body = (body or "").strip()[:8000]
    attachments = attachments or []
    if not body and not attachments:
        raise ValueError("Write a message first.")
    thread = get_thread(thread_id)
    if not thread:
        raise ValueError("Conversation not found.")
    user = get_user(uid)
    if not user or not user["active"]:
        raise PermissionError("Account is not active.")
    if not can_post(thread, user):
        raise PermissionError("Only managers can post in this channel.")
    msg_id = new_id()
    with _lock, db() as conn:
        conn.execute("INSERT INTO messages (id, thread_id, sender_id, body, attachments, created) "
                     "VALUES (?,?,?,?,?,?)",
                     (msg_id, thread_id, uid, body, json.dumps(attachments), _now()))
        conn.execute("UPDATE thread_members SET last_read=? WHERE thread_id=? AND user_id=?",
                     (_now(), thread_id, uid))
        recipients = [m for m in _thread_members(conn, thread_id) if m != uid]
    preview = body[:180] + ("…" if len(body) > 180 else "")
    if thread["kind"] == "dm":
        _notify(recipients, f"💬 New message from {user['name']}:\n{preview or '[file]'}")
    elif thread["id"] == "channel-company" and user["role"] in ("owner", "manager"):
        _notify(recipients, f"📢 {user['name']} posted an announcement:\n{preview or '[file]'}")
    return get_message(msg_id)


def get_message(msg_id):
    with db() as conn:
        row = conn.execute(
            "SELECT m.*, u.name sender_name, u.role sender_role, u.title sender_title "
            "FROM messages m LEFT JOIN users u ON u.id=m.sender_id WHERE m.id=?", (msg_id,)).fetchone()
    if not row:
        return None
    m = dict(row)
    try:
        m["attachments"] = json.loads(m.get("attachments") or "[]")
    except Exception:
        m["attachments"] = []
    return m


def unread_counts(uid):
    with _lock, db() as conn:
        _ensure_channel_membership(conn, uid)
        row = conn.execute(
            "SELECT COUNT(*) c FROM messages m JOIN thread_members tm "
            "ON tm.thread_id=m.thread_id AND tm.user_id=? "
            "WHERE m.sender_id<>? AND m.created > COALESCE(tm.last_read,'')",
            (uid, uid)).fetchone()
        notifications = conn.execute(
            "SELECT COUNT(*) c FROM notifications WHERE user_id=? AND read=0", (uid,)).fetchone()["c"]
        tasks = conn.execute(
            "SELECT COUNT(*) c FROM tasks WHERE assigned_to=? AND status<>'done'", (uid,)).fetchone()["c"]
    return {"messages": row["c"], "notifications": notifications, "tasks": tasks}


# ------------------------------------------------------------- team files
def add_team_file(uid, name, kind, size):
    fid = new_id()
    ext = os.path.splitext(name or "")[1].lower()[:10]
    filename = f"{fid}{ext}"
    with _lock, db() as conn:
        conn.execute("INSERT INTO team_files (id, user_id, filename, name, kind, size, created) "
                     "VALUES (?,?,?,?,?,?,?)", (fid, uid, filename, (name or "file")[:160], kind, int(size), _now()))
    return {"id": fid, "filename": filename, "name": (name or "file")[:160], "kind": kind,
            "size": int(size), "url": f"/api/team/files/{fid}"}


def get_team_file(fid):
    with db() as conn:
        row = conn.execute("SELECT * FROM team_files WHERE id=?", (fid,)).fetchone()
    return dict(row) if row else None


# ------------------------------------------------------------------ tasks
def create_task(title, details, assigned_to, assigned_by, priority="normal", due=""):
    title = (title or "").strip()[:160]
    if len(title) < 2:
        raise ValueError("Give the task a title.")
    assignee = get_user(assigned_to)
    if not assignee or not assignee["active"]:
        raise ValueError("Choose an active employee.")
    priority = priority if priority in PRIORITIES else "normal"
    tid = new_id()
    now = _now()
    with _lock, db() as conn:
        conn.execute("INSERT INTO tasks (id, title, details, assigned_to, assigned_by, status, "
                     "priority, due, created, updated) VALUES (?,?,?,?,?, 'todo', ?,?,?,?)",
                     (tid, title, (details or "").strip()[:4000], assigned_to, assigned_by,
                      priority, (due or "").strip()[:20], now, now))
        conn.execute("INSERT INTO notifications (id, user_id, kind, text, link, created) "
                     "VALUES (?,?, 'task', ?, '/team?tab=tasks', ?)",
                     (new_id(), assigned_to, f"New task from {get_user(assigned_by)['name']}: {title}", now))
    _notify([assigned_to], f"✅ New task from {get_user(assigned_by)['name']}:\n{title}\n"
                           f"Priority: {priority}" + (f"\nDue: {due}" if due else ""))
    return get_task(tid)


def get_task(tid):
    with db() as conn:
        row = conn.execute(
            "SELECT t.*, a.name assignee_name, b.name assigner_name FROM tasks t "
            "LEFT JOIN users a ON a.id=t.assigned_to LEFT JOIN users b ON b.id=t.assigned_by "
            "WHERE t.id=?", (tid,)).fetchone()
    return dict(row) if row else None


def list_tasks(uid, is_manager=False, status=None):
    sql = ("SELECT t.*, a.name assignee_name, a.role assignee_role, b.name assigner_name "
           "FROM tasks t LEFT JOIN users a ON a.id=t.assigned_to "
           "LEFT JOIN users b ON b.id=t.assigned_by")
    where, args = [], []
    if not is_manager:
        where.append("t.assigned_to=?")
        args.append(uid)
    if status:
        where.append("t.status=?")
        args.append(status)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += (" ORDER BY CASE t.status WHEN 'in_progress' THEN 0 WHEN 'blocked' THEN 1 "
            "WHEN 'todo' THEN 2 ELSE 3 END, "
            "CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, "
            "t.updated DESC")
    with db() as conn:
        return _rows(conn.execute(sql, args).fetchall())


def update_task(tid, uid, is_manager, status=None, title=None, details=None,
                priority=None, due=None, assigned_to=None):
    task = get_task(tid)
    if not task:
        raise ValueError("Task not found.")
    if not is_manager and task["assigned_to"] != uid:
        raise PermissionError("You can only update your own tasks.")
    sets, args = [], []
    if status is not None:
        if status not in TASK_STATUSES:
            raise ValueError("Invalid status.")
        sets.append("status=?")
        args.append(status)
    if is_manager:
        if title is not None and not str(title).strip():
            raise ValueError("Task title cannot be empty.")
        if assigned_to is not None:
            assignee = get_user(assigned_to)
            if not assignee or not assignee["active"]:
                raise ValueError("Choose an active employee.")
        if priority is not None and priority not in PRIORITIES:
            raise ValueError("Invalid priority.")
        for col, val in (("title", title), ("details", details), ("priority", priority),
                         ("due", due), ("assigned_to", assigned_to)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(str(val).strip()[:4000] if col in ("title", "details") else str(val).strip()[:40])
    if not sets:
        return task
    sets.append("updated=?")
    args.append(_now())
    args.append(tid)
    with _lock, db() as conn:
        conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", args)
    updated = get_task(tid)
    if status == "done" and task["assigned_to"] != uid:
        _notify([task["assigned_to"]], f"✅ Task marked done: {task['title']}")
    elif status and status != task["status"] and task["assigned_by"] != uid:
        _notify([task["assigned_by"]],
                f"🔄 {get_user(uid)['name']} moved '{task['title']}' to {status.replace('_', ' ')}.")
    return updated


def delete_task(tid):
    with _lock, db() as conn:
        conn.execute("DELETE FROM tasks WHERE id=?", (tid,))
    return True


# ---------------------------------------------------------- notifications
def list_notifications(uid, limit=20):
    with db() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY created DESC LIMIT ?",
            (uid, int(limit))).fetchall())
    return rows


def mark_notifications_read(uid):
    with _lock, db() as conn:
        conn.execute("UPDATE notifications SET read=1 WHERE user_id=? AND read=0", (uid,))


# ------------------------------------------------------------ AI threads
def get_or_create_ai_thread(uid, thread_id=None, title=None):
    with _lock, db() as conn:
        if thread_id:
            row = conn.execute("SELECT * FROM ai_threads WHERE id=? AND user_id=?",
                               (thread_id, uid)).fetchone()
            if not row:
                raise ValueError("Chat not found.")
            return dict(row)
        # No id means a brand-new conversation (the UI's "+ New chat").
        return _create_ai_thread(conn, uid, title or "New chat")


def _create_ai_thread(conn, uid, title):
    tid = new_id()
    now = _now()
    conn.execute("INSERT INTO ai_threads (id, user_id, title, created, updated) VALUES (?,?,?,?,?)",
                 (tid, uid, (title or "New chat")[:120], now, now))
    return {"id": tid, "user_id": uid, "title": (title or "New chat")[:120],
            "created": now, "updated": now}


def create_ai_thread(uid, title="New chat"):
    with _lock, db() as conn:
        return _create_ai_thread(conn, uid, title)


def get_ai_thread(uid, tid):
    with db() as conn:
        row = conn.execute("SELECT * FROM ai_threads WHERE id=? AND user_id=?", (tid, uid)).fetchone()
    return dict(row) if row else None


def list_ai_threads(uid, limit=60):
    with db() as conn:
        return _rows(conn.execute(
            "SELECT * FROM ai_threads WHERE user_id=? ORDER BY updated DESC LIMIT ?",
            (uid, int(limit))).fetchall())


def delete_ai_thread(uid, tid):
    thread = get_ai_thread(uid, tid)
    if not thread:
        return False
    with _lock, db() as conn:
        conn.execute("DELETE FROM ai_messages WHERE thread_id=?", (tid,))
        conn.execute("DELETE FROM ai_threads WHERE id=? AND user_id=?", (tid, uid))
    return True


def add_ai_message(thread_id, role, content, provider="", model="", task="", attachments=None):
    mid = new_id()
    with _lock, db() as conn:
        conn.execute("INSERT INTO ai_messages (id, thread_id, role, content, provider, model, task, "
                     "attachments, created) VALUES (?,?,?,?,?,?,?,?,?)",
                     (mid, thread_id, role, content, provider, model, task,
                      json.dumps(attachments or []), _now()))
        # First user message becomes the chat title.
        thread = conn.execute("SELECT * FROM ai_threads WHERE id=?", (thread_id,)).fetchone()
        if thread and role == "user" and (thread["title"] or "New chat") in ("New chat", ""):
            title = re.sub(r"\s+", " ", content).strip()[:70] or "New chat"
            conn.execute("UPDATE ai_threads SET title=? WHERE id=?", (title, thread_id))
        conn.execute("UPDATE ai_threads SET updated=? WHERE id=?", (_now(), thread_id))
    return get_ai_message(mid)


def get_ai_message(mid):
    with db() as conn:
        row = conn.execute("SELECT * FROM ai_messages WHERE id=?", (mid,)).fetchone()
    if not row:
        return None
    m = dict(row)
    try:
        m["attachments"] = json.loads(m.get("attachments") or "[]")
    except Exception:
        m["attachments"] = []
    return m


def ai_messages(thread_id, limit=200):
    with db() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM ai_messages WHERE thread_id=? ORDER BY created ASC LIMIT ?",
            (thread_id, int(limit))).fetchall())
    for m in rows:
        try:
            m["attachments"] = json.loads(m.get("attachments") or "[]")
        except Exception:
            m["attachments"] = []
    return rows


def add_ai_file(uid, filename, name, kind, size):
    fid = new_id()
    with _lock, db() as conn:
        conn.execute("INSERT INTO ai_files (id, user_id, filename, name, kind, size, created) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (fid, uid, filename, (name or "file")[:160], kind, int(size), _now()))
    return {"id": fid, "filename": filename, "name": (name or "file")[:160], "kind": kind,
            "size": int(size), "url": f"/api/ai/files/{fid}"}


def get_ai_file(fid):
    with db() as conn:
        row = conn.execute("SELECT * FROM ai_files WHERE id=?", (fid,)).fetchone()
    return dict(row) if row else None


# -------------------------------------------------------------- dashboard
def dashboard(uid):
    user = get_user(uid)
    is_manager = bool(user and user["is_manager"])
    tasks = list_tasks(uid, is_manager)
    open_tasks = [t for t in tasks if t["status"] != "done"]
    threads = list_threads(uid)
    unread = unread_counts(uid)
    announcements = []
    for t in threads:
        if t["id"] == "channel-company":
            try:
                _, msgs = thread_messages(t["id"], uid, limit=5)
                announcements = list(reversed(msgs))[:3]
            except Exception:
                pass
            break
    return {
        "user": user,
        "is_manager": is_manager,
        "tasks": open_tasks[:6],
        "task_counts": {
            "open": len(open_tasks),
            "done": len([t for t in tasks if t["status"] == "done"]),
        },
        "unread": unread,
        "threads": threads[:8],
        "announcements": announcements,
        "ai_threads": list_ai_threads(uid, limit=4),
        "notifications": list_notifications(uid, limit=6),
    }
