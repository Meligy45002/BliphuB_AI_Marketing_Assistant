import hmac
import os

from flask import (
    Flask, Response, abort, jsonify, render_template, request, send_from_directory,
)

import ads_routes
import ai_routes
import assistant
import auth
import generator
import hub
import rag_core
import store
import telegram_bot

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "300"))
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
os.makedirs(store.PROJECTS_PATH, exist_ok=True)
store.fail_stale_generations()

# Company hub: sessions, SQLite store, team + AI + ads blueprints.
auth.init_app(app)
app.register_blueprint(hub.bp)
app.register_blueprint(ai_routes.bp)
app.register_blueprint(ads_routes.bp)


# ------------------------------------------------------------- plumbing
@app.before_request
def protect_team_console():
    """Optional password for /admin and /api/admin (set ADMIN_PASSWORD in .env)."""
    if ADMIN_PASSWORD and (
        request.path.startswith("/admin") or request.path.startswith("/api/admin")
    ):
        basic = request.authorization
        if not basic or not hmac.compare_digest(basic.password or "", ADMIN_PASSWORD):
            return Response(
                "Authentication required.", 401,
                {"WWW-Authenticate": 'Basic realm="BliphuB Team Console"'},
            )
    # CSRF guard for the hub's state-changing JSON endpoints.
    blocked = auth.protect_api()
    if blocked:
        return blocked
    return None


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    return resp


@app.errorhandler(413)
def too_large(_e):
    return jsonify({"error": f"Upload too large. The limit is {MAX_UPLOAD_MB} MB."}), 413


def _project_or_404(pid):
    project = store.load(pid)
    if project is None:
        abort(404, description="Project not found.")
    return project


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(e, "description", "Not found.")}), 404
    return e


# --------------------------------------------------------------- client UI
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/config")
def config():
    return jsonify({
        "fields": store.BRIEF_FIELDS,
        "max_upload_mb": MAX_UPLOAD_MB,
        "image_ext": sorted(store.IMAGE_EXT),
        "video_ext": sorted(store.VIDEO_EXT),
    })


@app.route("/api/projects", methods=["POST"])
def create_project():
    return jsonify({"project": store.create_project()})


@app.route("/api/projects/<pid>")
def get_project(pid):
    return jsonify(_project_or_404(pid))


@app.route("/api/projects/<pid>/brief", methods=["PUT"])
def put_brief(pid):
    _project_or_404(pid)
    data = request.get_json(silent=True) or {}
    store.update_brief(pid, data)
    return jsonify({"project": store.load(pid)})


@app.route("/api/projects/<pid>/files", methods=["POST"])
def upload_files(pid):
    _project_or_404(pid)
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files received."}), 400
    saved, errors = [], []
    for f in files:
        try:
            saved.append(store.add_asset(pid, f))
        except ValueError as e:
            errors.append(str(e))
    status = 200 if saved else 400
    return jsonify({"saved": saved, "errors": errors,
                    "error": errors[0] if errors and not saved else None}), status


@app.route("/api/projects/<pid>/files/<asset_id>", methods=["DELETE"])
def remove_file(pid, asset_id):
    _project_or_404(pid)
    return jsonify({"removed": store.delete_asset(pid, asset_id)})


@app.route("/api/projects/<pid>/chat", methods=["POST"])
def chat(pid):
    _project_or_404(pid)
    data = request.get_json(silent=True) or {}
    text = (data.get("message") or "").strip()[:4000]
    attachments = [a for a in (data.get("attachments") or []) if isinstance(a, str)]
    if not text and not attachments:
        return jsonify({"error": "Message is empty."}), 400
    try:
        return jsonify(assistant.handle_chat(pid, text, attachments))
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502
    except Exception as e:  # keep the UI alive on unexpected errors
        return jsonify({"error": f"Unexpected error: {e}"}), 500


@app.route("/api/projects/<pid>/revisions", methods=["POST"])
def create_revision(pid):
    project = _project_or_404(pid)
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if len(text) < 5:
        return jsonify({"error": "Please describe what should be updated."}), 400
    kind, rel_id = (data.get("related_kind") or ""), (data.get("related_id") or "")
    valid = {
        "asset": {a["id"] for a in project["assets"]},
        "deliverable": {d["id"] for d in project["deliverables"]},
    }
    if kind not in valid or rel_id not in valid[kind]:
        kind, rel_id = "", ""
    store.add_revision(pid, text, kind, rel_id, data.get("attachments") or [])
    return jsonify({"project": store.load(pid)})


@app.route("/api/projects/<pid>/submit", methods=["POST"])
def submit(pid):
    project = _project_or_404(pid)
    missing = store.missing_required(project)
    try:
        store.submit(pid)
    except ValueError as e:
        return jsonify({"error": str(e), "missing": missing}), 400
    return jsonify({"project": store.load(pid)})


@app.route("/media/<pid>/<path:filename>")
def media(pid, filename):
    if not store.valid_id(pid):
        abort(404)
    return send_from_directory(store.files_dir(pid), filename, max_age=3600)


@app.route("/deliverables/<pid>/<path:filename>")
def deliverable_file(pid, filename):
    if not store.valid_id(pid):
        abort(404)
    download = request.args.get("download") == "1"
    kwargs = {}
    project = store.load(pid)
    if download and project:
        for d in project["deliverables"]:
            if d["file"] == filename:
                kwargs["download_name"] = d["name"]  # original file name for the client
    return send_from_directory(
        store.deliverables_dir(pid), filename, as_attachment=download, max_age=3600, **kwargs
    )


# ----------------------------------------------------------- team console
@app.route("/admin")
def admin():
    return render_template("admin.html")


@app.route("/api/admin/projects")
def admin_projects():
    return jsonify({"projects": store.list_projects()})


@app.route("/api/admin/projects/<pid>", methods=["GET", "PATCH"])
def admin_project(pid):
    _project_or_404(pid)
    if request.method == "PATCH":
        data = request.get_json(silent=True) or {}
        try:
            store.set_status(pid, data.get("status"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    return jsonify(store.load(pid))


@app.route("/api/admin/projects/<pid>/revisions/<rid>", methods=["PATCH"])
def admin_revision(pid, rid):
    _project_or_404(pid)
    data = request.get_json(silent=True) or {}
    try:
        store.update_revision(pid, rid, data.get("status"), data.get("team_reply"))
    except (KeyError, ValueError) as e:
        return jsonify({"error": str(e).strip("'")}), 400
    return jsonify(store.load(pid))


@app.route("/api/admin/projects/<pid>/deliverables", methods=["POST"])
def admin_deliver(pid):
    _project_or_404(pid)
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "Choose an image or video to send."}), 400
    try:
        store.add_deliverable(
            pid, f, request.form.get("note", ""), request.form.get("revision_id", "")
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(store.load(pid))


# AI generation (local ComfyUI)
@app.route("/api/admin/generate/status")
def generate_status():
    return jsonify(generator.status())


@app.route("/api/admin/projects/<pid>/generate", methods=["POST"])
def admin_generate(pid):
    _project_or_404(pid)
    data = request.get_json(silent=True) or {}
    try:
        gen = generator.start(
            pid, data.get("kind", ""), data.get("asset_id", ""),
            data.get("prompt", ""), data.get("denoise", 0.6),
        )
    except generator.GenerationError as e:
        return jsonify({"error": str(e)}), 400
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid settings."}), 400
    return jsonify({"generation": gen})


@app.route("/api/admin/projects/<pid>/generations/<gid>/send", methods=["POST"])
def admin_send_generation(pid, gid):
    _project_or_404(pid)
    data = request.get_json(silent=True) or {}
    try:
        store.send_generation(pid, gid, data.get("note", ""), data.get("revision_id", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(store.load(pid))


@app.route("/api/admin/projects/<pid>/generations/<gid>", methods=["DELETE"])
def admin_delete_generation(pid, gid):
    _project_or_404(pid)
    store.delete_generation(pid, gid)
    return jsonify(store.load(pid))


@app.route("/api/admin/generated/<pid>/<path:filename>")
def generated_file(pid, filename):
    if not store.valid_id(pid):
        abort(404)
    return send_from_directory(store.generated_dir(pid), filename, max_age=60)


# Knowledge base (company documents the assistant can answer from)
@app.route("/api/admin/documents", methods=["GET"])
def get_documents():
    return jsonify({"documents": rag_core.list_documents()})


@app.route("/api/admin/documents/upload", methods=["POST"])
def upload_documents():
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files received."}), 400
    saved, errors = [], []
    for f in files:
        try:
            saved.append(rag_core.save_uploaded_file(f.filename, f))
        except ValueError as e:
            errors.append(str(e))
    return jsonify({"saved": saved, "errors": errors})


@app.route("/api/admin/documents/<path:filename>", methods=["DELETE"])
def delete_document(filename):
    return jsonify({"removed": rag_core.delete_document(filename)})


@app.route("/api/admin/rebuild", methods=["POST"])
def rebuild():
    try:
        return jsonify({"ok": True, **rag_core.rebuild_index()})
    except FileNotFoundError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except RuntimeError as e:
        return jsonify({"ok": False, "error": str(e)}), 502


@app.route("/api/admin/wipe", methods=["POST"])
def wipe():
    rag_core.wipe_all_data()
    return jsonify({"ok": True})


# ------------------------------------------------------- telegram (free bot)
def _start_telegram_bot():
    """Start Telegram long-polling once, unless disabled or in a reloader parent."""
    if os.getenv("TELEGRAM_BOT_AUTOSTART", "true").lower() in ("0", "false", "no"):
        return
    if os.getenv("FLASK_DEBUG", "0") == "1" and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    try:
        telegram_bot.start_bot()
    except Exception:
        pass


_start_telegram_bot()


if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG", "0") == "1",
    )
