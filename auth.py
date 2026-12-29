"""
Authentication & access control for the BliphuB company hub.

- Passwords: PBKDF2-SHA256 (260k rounds), salt per user, constant-time check.
- Sessions: signed Flask cookie, HttpOnly + SameSite=Lax, 14 days.
- Roles: owner > manager > employee. Employee accounts are created with a
  one-time invite code, so nobody outside the company can sign up.
- First run: /setup creates the owner. It requires TEAM_SETUP_CODE (or the
  existing ADMIN_PASSWORD) as a setup code.
- APIs: state-changing requests must carry X-CSRF (a custom header), which a
  cross-site page cannot send without CORS - a simple CSRF defence on top of
  SameSite cookies.
"""

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque

from flask import (current_app, g, jsonify, redirect, request, session, url_for)

import company

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
SECRET_PATH = os.path.join(DATA_DIR, ".session_secret")
PBKDF2_ROUNDS = 260000
SESSION_DAYS = 14
MIN_PASSWORD = 8

_fails = defaultdict(deque)
_fails_lock = threading.Lock()
LOGIN_WINDOW = 600
LOGIN_MAX = 8


# ------------------------------------------------------------------ hashing
def hash_password(password):
    password = password or ""
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Password must be at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise ValueError("Password is too long.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    try:
        algo, rounds, salt_hex, digest_hex = (stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                                     bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False


# ----------------------------------------------------------------- secrets
def _load_secret():
    env_secret = os.getenv("SECRET_KEY", "").strip()
    if env_secret:
        return env_secret
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.isfile(SECRET_PATH):
        with open(SECRET_PATH, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
            if value:
                return value
    value = secrets.token_hex(32)
    with open(SECRET_PATH, "w", encoding="utf-8") as fh:
        fh.write(value)
    try:
        os.chmod(SECRET_PATH, 0o600)
    except Exception:
        pass
    return value


def init_app(app):
    app.secret_key = _load_secret()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("FORCE_HTTPS", "false").lower() in ("1", "true", "yes"),
        PERMANENT_SESSION_LIFETIME=SESSION_DAYS * 24 * 3600,
        MAX_CONTENT_LENGTH=app.config.get("MAX_CONTENT_LENGTH", 50 * 1024 * 1024),
    )
    company.init_db()


# ------------------------------------------------------------------ helpers
def current_user():
    if "user" in g:
        return g.user
    uid = session.get("uid")
    user = company.get_user(uid) if uid else None
    if user and not user["active"]:
        session.clear()
        user = None
    g.user = user
    return user


def login_user(user):
    session.clear()
    session.permanent = True
    session["uid"] = user["id"]
    session["csrf"] = secrets.token_urlsafe(24)
    company.touch(user["id"])


def logout_user():
    session.clear()


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def check_csrf():
    token = request.headers.get("X-CSRF", "")
    expected = session.get("csrf", "")
    return bool(token and expected and hmac.compare_digest(token, expected))


def protect_api():
    """Called from app.before_request for /api/hub|ai|ads|team writes."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    if not request.path.startswith(("/api/hub", "/api/ai", "/api/ads", "/api/team")):
        return None
    if not check_csrf():
        return jsonify({"error": "Your session expired. Please refresh the page."}), 403
    return None


def login_required(view):
    def wrapped(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Please sign in."}), 401
            return redirect(url_for("hub.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


def manager_required(view):
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Please sign in."}), 401
            return redirect(url_for("hub.login", next=request.full_path.rstrip("?")))
        if not user["is_manager"]:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Managers only."}), 403
            return redirect(url_for("hub.dashboard"))
        return view(*args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


def owner_required(view):
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            return jsonify({"error": "Please sign in."}), 401
        if user["role"] != "owner":
            return jsonify({"error": "Owner only."}), 403
        return view(*args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


# ------------------------------------------------------------------ login
def too_many_attempts(login):
    key = (request.remote_addr or "?", (login or "").lower())
    now = time.time()
    with _fails_lock:
        q = _fails[key]
        while q and now - q[0] > LOGIN_WINDOW:
            q.popleft()
        return len(q) >= LOGIN_MAX


def record_failure(login):
    key = (request.remote_addr or "?", (login or "").lower())
    with _fails_lock:
        _fails[key].append(time.time())


def clear_failures(login):
    key = (request.remote_addr or "?", (login or "").lower())
    with _fails_lock:
        _fails.pop(key, None)


def authenticate(login, password):
    user = company.get_user_by_login(login)
    if not user or not user.get("active"):
        return None
    if not verify_password(password, user.get("password_hash", "")):
        return None
    return user


# ------------------------------------------------------------------ setup
def needs_setup():
    return company.count_users() == 0


def _setup_codes():
    codes = []
    for name in ("TEAM_SETUP_CODE", "ADMIN_PASSWORD"):
        value = os.getenv(name, "").strip()
        if value:
            codes.append(value)
    return codes


def verify_setup_code(code):
    codes = _setup_codes()
    code = (code or "").strip()
    if codes:
        return any(hmac.compare_digest(code, c) for c in codes)
    # No code configured: allow only from this computer.
    return (request.remote_addr or "") in ("127.0.0.1", "::1")
