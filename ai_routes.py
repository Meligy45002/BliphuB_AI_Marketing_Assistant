"""
AI workspace routes
===================
Chat, designs, promo videos, model selection, file uploads and file serving.

Files are private to the employee who created them. Managers cannot read an
employee's AI chats or generated files; team sharing happens through Team Chat.
"""

import mimetypes
import os
import re

from flask import (Blueprint, abort, jsonify, request, send_from_directory)

import ai_workspace
import auth
import company
import meta_ads
import providers
import video_maker

bp = Blueprint("ai", __name__)

_MODES = {"auto", "design", "video", "council", "ads", "text", "help"}


@bp.route("/api/ai/status")
@auth.login_required
def status():
    user = auth.current_user()
    p = providers.provider_status()
    configured_text = [x for x in p["text"] if x["configured"]]
    return jsonify({
        "providers": p,
        "configured_text": len(configured_text),
        "configured_image": len([x for x in p["image"] if x["configured"]]),
        "video": video_maker.video_engine_status(),
        "meta": meta_ads.configured(),
        "modes": ["auto", "design", "video", "council", "ads"],
        "aspects": ai_workspace.ASPECTS,
        "default_model": configured_text[0]["id"] if configured_text else "",
        "threads": company.list_ai_threads(user["id"], limit=40),
        "user": {"name": user["name"], "role": user["role"]},
    })


@bp.route("/api/ai/threads")
@auth.login_required
def threads():
    user = auth.current_user()
    return jsonify({"threads": company.list_ai_threads(user["id"])})


@bp.route("/api/ai/threads", methods=["POST"])
@auth.login_required
def new_thread():
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "New chat").strip()[:80] or "New chat"
    return jsonify({"thread": company.create_ai_thread(user["id"], title)})


@bp.route("/api/ai/threads/<tid>", methods=["DELETE"])
@auth.login_required
def delete_thread(tid):
    user = auth.current_user()
    if not company.get_ai_thread(user["id"], tid):
        return jsonify({"error": "Chat not found."}), 404
    company.delete_ai_thread(user["id"], tid)
    return jsonify({"ok": True})


@bp.route("/api/ai/threads/<tid>/messages")
@auth.login_required
def messages(tid):
    user = auth.current_user()
    thread = company.get_ai_thread(user["id"], tid)
    if not thread:
        return jsonify({"error": "Chat not found."}), 404
    return jsonify({"thread": thread, "messages": company.ai_messages(tid)})


@bp.route("/api/ai/chat", methods=["POST"])
@auth.login_required
def chat():
    user = auth.current_user()
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()[:8000]
    mode = (data.get("mode") or "auto").strip().lower()
    if mode not in _MODES:
        mode = "auto"
    aspect = (data.get("aspect") or "square").strip().lower()
    if aspect not in ai_workspace.ASPECTS:
        aspect = "square"
    try:
        count = max(1, min(3, int(data.get("count") or 1)))
    except (TypeError, ValueError):
        count = 1
    thread_id = (data.get("thread_id") or "").strip() or None
    if thread_id and not company.get_ai_thread(user["id"], thread_id):
        return jsonify({"error": "Chat not found."}), 404
    attachment_ids = [str(x) for x in (data.get("attachments") or [])][:5]
    model = (data.get("model") or "").strip() or None
    date_preset = (data.get("date_preset") or "last_7d").strip()
    if date_preset not in meta_ads.DATE_PRESETS:
        date_preset = "last_7d"
    try:
        result = ai_workspace.handle(
            user, text, mode=mode, thread_id=thread_id, attachment_ids=attachment_ids,
            aspect=aspect, count=count, model=model, date_preset=date_preset)
        result["ok"] = True
        return jsonify(result)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403


@bp.route("/api/ai/upload", methods=["POST"])
@auth.login_required
def upload():
    user = auth.current_user()
    files = request.files.getlist("files")[:5]
    if not files:
        return jsonify({"error": "Choose an image or video first."}), 400
    saved, errors = [], []
    for fs in files:
        try:
            saved.append(ai_workspace.save_upload(user["id"], fs))
        except ValueError as e:
            errors.append(str(e))
    if not saved:
        return jsonify({"error": errors[0] if errors else "Upload failed.",
                        "errors": errors}), 400
    return jsonify({"files": saved, "errors": errors})


@bp.route("/api/ai/files/<fid>")
@auth.login_required
def file(fid):
    user = auth.current_user()
    if not re.match(r"^[a-f0-9]{8,32}$", fid or ""):
        abort(404)
    rec = company.get_ai_file(fid)
    if not rec or rec["user_id"] != user["id"]:
        abort(404)
    mime = mimetypes.guess_type(rec["filename"])[0] or "application/octet-stream"
    return send_from_directory(ai_workspace.AI_FILES_DIR, rec["filename"],
                               mimetype=mime, max_age=3600, download_name=rec["name"],
                               as_attachment=False)
