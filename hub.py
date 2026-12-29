"""
Company hub web routes
======================
Pages + JSON APIs for:
  * sign in / first-run setup / employee invites
  * dashboard
  * team messaging (channels, DMs, attachments)
  * tasks (managers assign, employees update)
  * connections (AI keys, Telegram, Meta, video engine, company accounts)

Every page requires a signed-in employee; managers get extra abilities.
"""

import hmac
import mimetypes
import os
import re
import secrets
import uuid

from flask import (Blueprint, abort, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)

import auth
import company
import meta_ads
import providers
import telegram_bot
import video_maker

bp = Blueprint("hub", __name__)

TEAM_FILES_DIR = company.TEAM_FILES_DIR
TEAM_FILE_EXT = {
    ".jpg": "image", ".jpeg": "image", ".png": "image", ".gif": "image",
    ".webp": "image", ".mp4": "video", ".mov": "video", ".webm": "video",
    ".pdf": "file", ".docx": "file", ".doc": "file", ".xlsx": "file",
    ".xls": "file", ".txt": "file", ".csv": "file", ".zip": "file", ".ai": "file",
    ".psd": "file", ".sketch": "file", ".fig": "file",
}
TEAM_UPLOAD_MB = int(os.getenv("TEAM_UPLOAD_MB", "25"))
SETTING_MAX = 300


SETTINGS_FIELDS = [
    # --- free AI providers -------------------------------------------------
    {"key": "GEMINI_API_KEY", "label": "Google Gemini API key", "group": "Free AI models",
     "secret": True, "link": "https://aistudio.google.com/apikey",
     "help": "Free daily quota. Handles text, image understanding and image generation."},
    {"key": "GROQ_API_KEY", "label": "Groq API key", "group": "Free AI models",
     "secret": True, "link": "https://console.groq.com/keys",
     "help": "Very fast free Llama models within rate limits."},
    {"key": "OPENROUTER_API_KEY", "label": "OpenRouter API key", "group": "Free AI models",
     "secret": True, "link": "https://openrouter.ai/keys",
     "help": "Use a model id ending in ':free' (see advanced settings)."},
    {"key": "MISTRAL_API_KEY", "label": "Mistral API key", "group": "Free AI models",
     "secret": True, "link": "https://console.mistral.ai/api-keys",
     "help": "Free experiment tier."},
    {"key": "CEREBRAS_API_KEY", "label": "Cerebras API key", "group": "Free AI models",
     "secret": True, "link": "https://cloud.cerebras.ai/",
     "help": "Free developer tier, extremely fast."},
    {"key": "GITHUB_TOKEN", "label": "GitHub token (Models)", "group": "Free AI models",
     "secret": True, "link": "https://github.com/settings/tokens",
     "help": "Fine-grained token with 'models: read' permission."},
    {"key": "HF_TOKEN", "label": "Hugging Face token", "group": "Free AI models",
     "secret": True, "link": "https://huggingface.co/settings/tokens",
     "help": "Free monthly inference credits for images (and optional video)."},
    {"key": "CF_ACCOUNT_ID", "label": "Cloudflare account ID", "group": "Free AI models",
     "secret": False, "link": "https://dash.cloudflare.com/",
     "help": "Already used by the client portal image generator."},
    {"key": "CF_API_TOKEN", "label": "Cloudflare API token", "group": "Free AI models",
     "secret": True, "link": "https://dash.cloudflare.com/profile/api-tokens",
     "help": "Needs Workers AI permission."},
    # --- paid AI (optional) ------------------------------------------------
    {"key": "OPENAI_API_KEY", "label": "OpenAI API key", "group": "Paid (optional)",
     "secret": True, "link": "https://platform.openai.com/api-keys",
     "help": "Only used if paid providers are allowed or you pick it explicitly."},
    {"key": "ANTHROPIC_API_KEY", "label": "Anthropic (Claude) API key", "group": "Paid (optional)",
     "secret": True, "link": "https://console.anthropic.com/settings/keys",
     "help": "Strong for strategy and long-form writing. Billed per token."},
    # --- routing -----------------------------------------------------------
    {"key": "ALLOW_PAID", "label": "Paid providers", "group": "Routing",
     "type": "select", "options": [("false", "Free models only (recommended)"),
                                   ("true", "Allow paid models automatically")],
     "help": "Off by default so the hub stays free. Images still use free providers first."},
    {"key": "AI_COUNCIL_MAX", "label": "Models in the AI council", "group": "Routing",
     "type": "number", "min": 2, "max": 5,
     "help": "How many different models to consult in '/best' mode (2-5)."},
    # --- Meta Ads -----------------------------------------------------------
    {"key": "META_ACCESS_TOKEN", "label": "Meta access token", "group": "Meta Ads",
     "secret": True, "link": "https://developers.facebook.com/tools/explorer/",
     "help": "Needs ads_read + ads_management (and pages_show_list, pages_manage_ads for creatives). "
             "Prefer a long-lived System User token from Business Settings."},
    {"key": "META_AD_ACCOUNT_ID", "label": "Ad account ID", "group": "Meta Ads",
     "help": "Example: act_1234567890 or just 1234567890."},
    {"key": "META_PAGE_ID", "label": "Facebook Page ID", "group": "Meta Ads",
     "help": "Optional. Lets the app build the ad creative and paused ad automatically."},
    {"key": "META_API_VERSION", "label": "Marketing API version", "group": "Meta Ads",
     "help": "Default v23.0. Change only if Meta asks you to."},
    # --- Telegram ----------------------------------------------------------
    {"key": "TELEGRAM_BOT_TOKEN", "label": "Telegram bot token", "group": "Telegram",
     "secret": True, "link": "https://t.me/BotFather",
     "help": "Create a bot with @BotFather (free), paste the token, Save, then test."},
    {"key": "APP_URL", "label": "Hub public address", "group": "Telegram",
     "help": "Address employees use to open the hub, e.g. https://hub.yourcompany.com "
             "or http://192.168.1.10:5000 on the office network."},
    # --- video -------------------------------------------------------------
    {"key": "FFMPEG_PATH", "label": "ffmpeg.exe path", "group": "Video studio",
     "help": "Usually auto-detected. Set this if MP4 rendering says ffmpeg is missing."},
    {"key": "TTS_VOICE", "label": "Voiceover voice", "group": "Video studio",
     "help": "Example: en-US-AriaNeural, ar-EG-SalmaNeural. Leave empty to auto-pick by language."},
    # --- advanced model ids ------------------------------------------------
    {"key": "GEMINI_TEXT_MODEL", "label": "Gemini text model", "group": "Advanced model ids"},
    {"key": "GEMINI_IMAGE_MODEL", "label": "Gemini image model", "group": "Advanced model ids"},
    {"key": "GROQ_MODEL", "label": "Groq model", "group": "Advanced model ids"},
    {"key": "OPENROUTER_MODEL", "label": "OpenRouter model", "group": "Advanced model ids"},
    {"key": "OPENAI_TEXT_MODEL", "label": "OpenAI text model", "group": "Advanced model ids"},
    {"key": "OPENAI_IMAGE_MODEL", "label": "OpenAI image model", "group": "Advanced model ids"},
    {"key": "ANTHROPIC_MODEL", "label": "Anthropic model", "group": "Advanced model ids"},
    {"key": "CF_TEXT_MODEL", "label": "Cloudflare text model", "group": "Advanced model ids"},
    {"key": "CF_IMAGE_MODEL", "label": "Cloudflare image model", "group": "Advanced model ids"},
    {"key": "HF_IMAGE_MODEL", "label": "Hugging Face image model", "group": "Advanced model ids"},
    {"key": "HF_VIDEO_MODEL", "label": "Hugging Face video model (experimental)", "group": "Advanced model ids"},
]
_FIELD_BY_KEY = {f["key"]: f for f in SETTINGS_FIELDS}
_SECRET_KEYS = {f["key"] for f in SETTINGS_FIELDS if f.get("secret")}


# ------------------------------------------------------------------ helpers
def _safe_next(target):
    target = (target or "").strip()
    if target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("hub.dashboard")


def _form_csrf_ok():
    token = request.form.get("csrf", "")
    expected = session.get("csrf", "")
    return bool(token and expected and hmac.compare_digest(token, expected))


def _ctx(nav, **extra):
    user = auth.current_user()
    base = {
        "user": user,
        "csrf": auth.csrf_token(),
        "nav": nav,
        "app_url": providers.env("APP_URL", request.url_root.rstrip("/")),
        "is_manager": bool(user and user["is_manager"]),
        "meta_connected": meta_ads.configured(),
        "telegram_connected": telegram_bot.configured(),
    }
    base.update(extra)
    return base


def _json_guard(fn):
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except PermissionError as e:
            return jsonify({"error": str(e)}), 403
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        except meta_ads.MetaError as e:
            return jsonify({"error": str(e), "meta_code": e.code}), 502
        except providers.RouterError as e:
            return jsonify({"error": str(e)}), 502
    wrapped.__name__ = fn.__name__
    return wrapped


def _int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


# -------------------------------------------------------------------- pages
@bp.route("/login", methods=["GET", "POST"])
def login():
    if auth.needs_setup():
        return redirect(url_for("hub.setup"))
    if auth.current_user():
        return redirect(url_for("hub.dashboard"))
    error = ""
    next_url = request.values.get("next", "")
    if request.method == "POST":
        if not _form_csrf_ok():
            error = "Your session expired. Please try again."
        else:
            login_value = (request.form.get("login") or "").strip()
            password = request.form.get("password") or ""
            if auth.too_many_attempts(login_value):
                error = "Too many attempts. Wait 10 minutes and try again."
            else:
                user = auth.authenticate(login_value, password)
                if user:
                    auth.clear_failures(login_value)
                    auth.login_user(user)
                    return redirect(_safe_next(next_url))
                auth.record_failure(login_value)
                error = "Wrong username/email or password."
    return render_template("login.html", csrf=auth.csrf_token(), error=error,
                           next=next_url, setup=False), (400 if error else 200)


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    if not auth.needs_setup():
        return redirect(url_for("hub.login"))
    error = ""
    form = {}
    if request.method == "POST":
        form = {k: (request.form.get(k) or "").strip() for k in
                ("code", "name", "username", "email")}
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm") or ""
        if not _form_csrf_ok():
            error = "Your session expired. Please reload the page."
        elif not auth.verify_setup_code(form["code"]):
            error = "Wrong setup code. Use TEAM_SETUP_CODE or your ADMIN_PASSWORD from .env."
        elif not form["name"] or not form["username"]:
            error = "Name and username are required."
        elif password != confirm:
            error = "The two passwords do not match."
        else:
            try:
                user = company.create_user(form["name"], form["username"],
                                           auth.hash_password(password), role="owner",
                                           email=form["email"], title="Owner")
                auth.login_user(user)
                return redirect(url_for("hub.dashboard"))
            except ValueError as e:
                error = str(e)
    return render_template("login.html", csrf=auth.csrf_token(), error=error,
                           setup=True, form=form), (400 if error else 200)


@bp.route("/join/<code>", methods=["GET", "POST"])
def join(code):
    invite = company.get_invite(code)
    if not invite or not invite["usable"]:
        return render_template("login.html", csrf=auth.csrf_token(), setup=False,
                               error="This invite link is invalid, used or expired. "
                                     "Ask your manager for a new one.", join=False), 404
    error = ""
    form = {}
    if request.method == "POST":
        form = {k: (request.form.get(k) or "").strip() for k in ("name", "username", "email")}
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm") or ""
        if not _form_csrf_ok():
            error = "Your session expired. Please reload the page."
        elif not form["name"] or not form["username"]:
            error = "Name and username are required."
        elif password != confirm:
            error = "The two passwords do not match."
        else:
            user = None
            try:
                user = company.create_user(form["name"], form["username"],
                                           auth.hash_password(password), role=invite["role"],
                                           email=form["email"],
                                           title="Manager" if invite["role"] == "manager" else "")
                company.consume_invite(code, user["id"])
                auth.login_user(user)
                return redirect(url_for("hub.dashboard"))
            except ValueError as e:
                if user:
                    company.set_user_active(user["id"], False)
                error = str(e)
    return render_template("join.html", csrf=auth.csrf_token(), invite=invite,
                           code=code, error=error, form=form), (400 if error else 200)


@bp.route("/logout", methods=["POST"])
def logout():
    if _form_csrf_ok():
        auth.logout_user()
    return redirect(url_for("hub.login"))


@bp.route("/hub")
@auth.login_required
def dashboard():
    return render_template("dashboard.html", **_ctx("dashboard"))


@bp.route("/workspace")
@auth.login_required
def workspace():
    return render_template("workspace.html", **_ctx("workspace"))


@bp.route("/team")
@auth.login_required
def team():
    return render_template("team.html", **_ctx("team"))


@bp.route("/ads")
@auth.manager_required
def ads():
    return render_template("ads.html", **_ctx("ads"))


@bp.route("/connections")
@auth.login_required
def connections():
    return render_template("connections.html", **_ctx("connections"))


# --------------------------------------------------------------- hub APIs
@bp.route("/api/hub/me")
@auth.login_required
def me():
    user = auth.current_user()
    status = providers.provider_status(check_local=False)
    configured = sum(1 for p in status["text"] if p["configured"] and not p["missing"])
    return jsonify({
        "user": user,
        "is_manager": user["is_manager"],
        "telegram_linked": bool(user.get("telegram_linked")),
        "unread": company.unread_counts(user["id"]),
        "features": {
            "ai_models": configured,
            "meta": meta_ads.configured(),
            "telegram": telegram_bot.configured(),
            "video_mp4": bool(video_maker.find_ffmpeg()),
            "voiceover": video_maker.tts_available(),
        },
        "app_url": providers.env("APP_URL", request.url_root.rstrip("/")),
    })


@bp.route("/api/hub/unread")
@auth.login_required
def unread():
    user = auth.current_user()
    return jsonify(company.unread_counts(user["id"]))


@bp.route("/api/hub/dashboard")
@auth.login_required
def dashboard_data():
    user = auth.current_user()
    data = company.dashboard(user["id"])
    data["features"] = {
        "meta": meta_ads.configured(),
        "telegram": telegram_bot.configured(),
        "video_mp4": bool(video_maker.find_ffmpeg()),
        "ai_models": sum(1 for p in providers.provider_status(check_local=False)["text"] if p["configured"]),
    }
    return jsonify(data)


@bp.route("/api/hub/notifications/read", methods=["POST"])
@auth.login_required
def notifications_read():
    company.mark_notifications_read(auth.current_user()["id"])
    return jsonify({"ok": True})


@bp.route("/api/hub/password", methods=["POST"])
@auth.login_required
@_json_guard
def change_password():
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    current = data.get("current") or ""
    new = data.get("new") or ""
    if not auth.verify_password(current, _password_hash(user["id"])):
        raise ValueError("Your current password is wrong.")
    if new != (data.get("confirm") or ""):
        raise ValueError("The two new passwords do not match.")
    company.update_password_hash(user["id"], auth.hash_password(new))
    return jsonify({"ok": True})


def _password_hash(uid):
    with company.db() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()
    return row["password_hash"] if row else ""


@bp.route("/api/hub/profile", methods=["PATCH"])
@auth.login_required
@_json_guard
def update_profile():
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    updated = company.update_profile(user["id"], name=data.get("name"),
                                     email=data.get("email"), title=data.get("title"))
    return jsonify({"user": updated})


# ------------------------------------------------------------ company admin
@bp.route("/api/hub/users")
@auth.login_required
def users():
    actor = auth.current_user()
    include_inactive = actor["is_manager"]
    rows = company.list_users(include_inactive=include_inactive)
    if not include_inactive:
        rows = [u for u in rows if u["active"]]
    unread_by_thread = {}
    return jsonify({"users": rows, "is_manager": actor["is_manager"]})


@bp.route("/api/hub/users", methods=["POST"])
@auth.manager_required
@_json_guard
def create_user():
    actor = auth.current_user()
    data = request.get_json(silent=True) or {}
    role = (data.get("role") or "employee").strip()
    if role not in ("employee", "manager"):
        raise ValueError("Choose employee or manager.")
    if actor["role"] != "owner" and role == "manager":
        raise ValueError("Only the owner can create another manager.")
    password = (data.get("password") or "").strip()
    generated = False
    if not password:
        password = secrets.token_urlsafe(9)
        generated = True
    user = company.create_user((data.get("name") or "").strip(),
                               (data.get("username") or "").strip(),
                               auth.hash_password(password), role=role,
                               email=(data.get("email") or "").strip(),
                               title=(data.get("title") or "").strip())
    return jsonify({"user": user, "temporary_password": password if generated else "",
                    "ok": True})


@bp.route("/api/hub/users/<uid>", methods=["PATCH"])
@auth.manager_required
@_json_guard
def update_user(uid):
    actor = auth.current_user()
    target = company.get_user(uid)
    if not target:
        raise ValueError("User not found.")
    if target["role"] == "owner" and actor["role"] != "owner":
        raise PermissionError("Only the owner can change an owner account.")
    if target["role"] == "manager" and actor["role"] != "owner" and target["id"] != actor["id"]:
        raise PermissionError("Only the owner can manage another manager.")
    data = request.get_json(silent=True) or {}
    if "active" in data:
        company.set_user_active(uid, bool(data.get("active")), actor_id=actor["id"])
    if "role" in data and data["role"] != target["role"]:
        if actor["role"] != "owner":
            raise PermissionError("Only the owner can change roles.")
        company.set_user_role(uid, data.get("role"))
    if any(k in data for k in ("name", "email", "title")):
        company.update_profile(uid, name=data.get("name"), email=data.get("email"),
                               title=data.get("title"))
    return jsonify({"user": company.get_user(uid)})


@bp.route("/api/hub/invites")
@auth.manager_required
def invites():
    return jsonify({"invites": company.list_invites(),
                    "join_base": request.url_root.rstrip("/") + "/join/"})


@bp.route("/api/hub/invites", methods=["POST"])
@auth.manager_required
@_json_guard
def create_invite():
    actor = auth.current_user()
    data = request.get_json(silent=True) or {}
    role = data.get("role") or "employee"
    if actor["role"] != "owner" and role == "manager":
        raise ValueError("Only the owner can invite a manager.")
    invite = company.create_invite(role, actor["id"], days=_int(data.get("days"), 7, 1, 30))
    invite["join_url"] = request.url_root.rstrip("/") + "/join/" + invite["code"]
    return jsonify({"invite": invite})


@bp.route("/api/hub/invites/<code>", methods=["DELETE"])
@auth.manager_required
def revoke_invite(code):
    return jsonify({"removed": company.delete_invite(code)})


# --------------------------------------------------------------- telegram
@bp.route("/api/hub/telegram/link-code", methods=["POST"])
@auth.login_required
@_json_guard
def telegram_link_code():
    user = auth.current_user()
    code = company.create_link_code(user["id"])
    st = telegram_bot.status()
    return jsonify({**code,
                    "bot_username": st.get("username") or providers.env("TELEGRAM_BOT_USERNAME"),
                    "configured": telegram_bot.configured(),
                    "instructions": "Open your Telegram bot and send: /link " + code["code"]})


@bp.route("/api/hub/telegram/unlink", methods=["POST"])
@auth.login_required
def telegram_unlink():
    user = auth.current_user()
    company.set_telegram_id(user["id"], "")
    return jsonify({"ok": True})


# --------------------------------------------------------------- settings
def _setting_value(field):
    value = providers.env(field["key"])
    if field.get("secret"):
        return providers.mask_secret(value)
    return value


def settings_payload():
    user = auth.current_user()
    fields = []
    for f in SETTINGS_FIELDS:
        item = {k: f[k] for k in f if k not in ("secret",)}
        if f.get("secret"):
            item["secret"] = True
        value = _setting_value(f)
        item["value"] = value
        item["is_set"] = bool(providers.env(f["key"]))
        fields.append(item)
    payload = {
        "is_manager": user["is_manager"],
        "fields": fields if user["is_manager"] else [],
        "providers": providers.provider_status() if user["is_manager"] else None,
        "telegram": telegram_bot.status(),
        "meta": meta_ads.status() if user["is_manager"] else None,
        "video": video_maker.video_engine_status(),
        "app_url": providers.env("APP_URL", request.url_root.rstrip("/")),
        "allow_paid": providers.allow_paid(),
        "invite_base": request.url_root.rstrip("/") + "/join/",
    }
    return payload


@bp.route("/api/hub/settings")
@auth.login_required
def get_settings():
    return jsonify(settings_payload())


@bp.route("/api/hub/settings", methods=["POST"])
@auth.manager_required
@_json_guard
def save_settings():
    data = request.get_json(silent=True) or {}
    values = data.get("values") or {}
    if not isinstance(values, dict):
        raise ValueError("Invalid settings.")
    updates = {}
    for key, raw in values.items():
        if key not in _FIELD_BY_KEY:
            continue
        value = str(raw if raw is not None else "").strip()
        if not value or value.startswith("••••"):
            continue
        if value == "__CLEAR__":
            updates[key] = ""
            continue
        if len(value) > SETTING_MAX:
            raise ValueError(f"{_FIELD_BY_KEY[key]['label']} is too long.")
        if key in ("ALLOW_PAID",):
            value = "true" if value.lower() in ("1", "true", "yes", "on") else "false"
        if key == "AI_COUNCIL_MAX":
            value = str(_int(value, 3, 2, 5))
        if key == "APP_URL" and not value.startswith(("http://", "https://")):
            raise ValueError("The hub address must start with http:// or https://.")
        if key == "FFMPEG_PATH" and value and not os.path.isfile(value.strip('"')):
            raise ValueError("ffmpeg.exe was not found at that path.")
        if key == "META_AD_ACCOUNT_ID":
            value = re.sub(r"[^0-9]", "", value)
            if len(value) < 5:
                raise ValueError("That ad account id looks too short.")
        updates[key] = value
    if not updates:
        return jsonify({"ok": True, "settings": settings_payload(), "changed": 0})
    old_telegram = providers.env("TELEGRAM_BOT_TOKEN")
    providers.update_env(updates)
    video_maker._FFMPEG_CACHE["checked"] = 0
    if "TELEGRAM_BOT_TOKEN" in updates and providers.env("TELEGRAM_BOT_TOKEN") != old_telegram:
        try:
            telegram_bot.reload_bot()
        except Exception:
            pass
    return jsonify({"ok": True, "changed": len(updates), "settings": settings_payload()})


@bp.route("/api/hub/test/ai", methods=["POST"])
@auth.manager_required
@_json_guard
def test_ai():
    result = providers.chat(
        [{"role": "user", "content": "Reply with exactly: OK"}],
        task="general", max_tokens=10, temperature=0, timeout=45)
    return jsonify({"ok": True, "provider": result["provider_label"], "model": result["model"],
                    "free": result["free"], "reply": result["text"][:100],
                    "attempts": result.get("attempts", [])})


@bp.route("/api/hub/test/meta", methods=["POST"])
@auth.manager_required
@_json_guard
def test_meta():
    return jsonify({"ok": True, "account": meta_ads.test_connection()["account"]})


@bp.route("/api/hub/test/telegram", methods=["POST"])
@auth.manager_required
@_json_guard
def test_telegram():
    return jsonify({"ok": True, **telegram_bot.test_connection()})


# ---------------------------------------------------------------- team API
@bp.route("/api/team/threads")
@auth.login_required
def team_threads():
    user = auth.current_user()
    threads = company.list_threads(user["id"])
    for t in threads:
        t["can_post"] = (t["kind"] == "dm") or bool(t["allow_member_posts"]) or user["is_manager"]
    return jsonify({"threads": threads})


@bp.route("/api/team/dm", methods=["POST"])
@auth.login_required
@_json_guard
def team_dm():
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    other = data.get("user_id") or ""
    if other == user["id"]:
        raise ValueError("You cannot message yourself.")
    if not company.get_user(other):
        raise ValueError("That colleague was not found.")
    thread = company.get_or_create_dm(user["id"], other)
    return jsonify({"thread": thread})


@bp.route("/api/team/channels", methods=["POST"])
@auth.manager_required
@_json_guard
def team_channel():
    data = request.get_json(silent=True) or {}
    thread = company.create_channel(data.get("name"), auth.current_user()["id"],
                                    allow_member_posts=bool(data.get("allow_member_posts", True)))
    return jsonify({"thread": thread})


@bp.route("/api/team/threads/<tid>/messages")
@auth.login_required
def team_messages(tid):
    user = auth.current_user()
    try:
        thread, messages = company.thread_messages(tid, user["id"])
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    thread["can_post"] = (thread["kind"] == "dm") or bool(thread["allow_member_posts"]) or user["is_manager"]
    return jsonify({"thread": thread, "messages": messages,
                    "me": user["id"], "unread": company.unread_counts(user["id"])})


@bp.route("/api/team/threads/<tid>/messages", methods=["POST"])
@auth.login_required
@_json_guard
def team_send(tid):
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    body = (data.get("body") or "").strip()
    attachments = []
    for aid in (data.get("attachments") or [])[:5]:
        rec = company.get_team_file(aid)
        if rec:
            attachments.append({"id": rec["id"], "name": rec["name"], "kind": rec["kind"],
                                "size": rec["size"], "url": f"/api/team/files/{rec['id']}"})
    msg = company.post_message(tid, user["id"], body, attachments)
    return jsonify({"message": msg})


@bp.route("/api/team/upload", methods=["POST"])
@auth.login_required
@_json_guard
def team_upload():
    user = auth.current_user()
    files = request.files.getlist("files")[:5]
    if not files:
        raise ValueError("Choose a file first.")
    saved = []
    for fs in files:
        name = os.path.basename(fs.filename or "file")[:160]
        ext = os.path.splitext(name)[1].lower()
        if ext not in TEAM_FILE_EXT:
            raise ValueError(f"'{name}' is not a supported file type.")
        fid = uuid.uuid4().hex[:16]
        filename = fid + ext
        os.makedirs(TEAM_FILES_DIR, exist_ok=True)
        dest = os.path.join(TEAM_FILES_DIR, filename)
        fs.save(dest)
        size = os.path.getsize(dest)
        if size == 0:
            os.remove(dest)
            raise ValueError(f"'{name}' is empty.")
        if size > TEAM_UPLOAD_MB * 1024 * 1024:
            os.remove(dest)
            raise ValueError(f"'{name}' is larger than {TEAM_UPLOAD_MB} MB.")
        rec = company.add_team_file(user["id"], name, TEAM_FILE_EXT[ext], size)
        # company generated its own filename; rename to it to keep the DB authoritative
        os.replace(dest, os.path.join(TEAM_FILES_DIR, rec["filename"]))
        saved.append(rec)
    return jsonify({"files": saved})


@bp.route("/api/team/files/<fid>")
@auth.login_required
def team_file(fid):
    if not re.match(r"^[a-f0-9]{8,32}$", fid or ""):
        abort(404)
    rec = company.get_team_file(fid)
    if not rec:
        abort(404)
    mime = mimetypes.guess_type(rec["filename"])[0] or "application/octet-stream"
    return send_from_directory(TEAM_FILES_DIR, rec["filename"], mimetype=mime,
                               max_age=3600, download_name=rec["name"], as_attachment=False)


@bp.route("/api/team/directory")
@auth.login_required
def team_directory():
    user = auth.current_user()
    users = company.list_users(include_inactive=user["is_manager"])
    threads = company.list_threads(user["id"])
    dm_by_other = {}
    for t in threads:
        if t["kind"] == "dm" and t.get("other"):
            dm_by_other[t["other"]["id"]] = t["id"]
    out = []
    for u in users:
        if u["id"] == user["id"]:
            continue
        if not u["active"]:
            continue
        out.append({"id": u["id"], "name": u["name"], "role": u["role"], "title": u["title"],
                    "telegram_linked": u["telegram_linked"], "last_seen": u["last_seen"],
                    "dm_thread": dm_by_other.get(u["id"], "")})
    return jsonify({"users": out})


@bp.route("/api/team/tasks")
@auth.login_required
def team_tasks():
    user = auth.current_user()
    status = request.args.get("status") or None
    if status and status not in company.TASK_STATUSES:
        status = None
    return jsonify({"tasks": company.list_tasks(user["id"], user["is_manager"], status),
                    "is_manager": user["is_manager"],
                    "statuses": list(company.TASK_STATUSES),
                    "priorities": list(company.PRIORITIES)})


@bp.route("/api/team/tasks", methods=["POST"])
@auth.manager_required
@_json_guard
def team_task_create():
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    task = company.create_task(data.get("title"), data.get("details"),
                               data.get("assigned_to"), user["id"],
                               priority=data.get("priority", "normal"), due=data.get("due", ""))
    return jsonify({"task": task})


@bp.route("/api/team/tasks/<tid>", methods=["PATCH"])
@auth.login_required
@_json_guard
def team_task_update(tid):
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    task = company.update_task(tid, user["id"], user["is_manager"],
                               status=data.get("status"), title=data.get("title"),
                               details=data.get("details"), priority=data.get("priority"),
                               due=data.get("due"), assigned_to=data.get("assigned_to"))
    return jsonify({"task": task})


@bp.route("/api/team/tasks/<tid>", methods=["DELETE"])
@auth.manager_required
@_json_guard
def team_task_delete(tid):
    if not company.get_task(tid):
        raise ValueError("Task not found.")
    company.delete_task(tid)
    return jsonify({"ok": True})
