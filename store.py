"""
BliphuB project store
---------------------
Every client project lives in its own folder:

    data/projects/<project_id>/
        project.json      brief, chat history, file list, update requests
        files/            images & videos uploaded by the client
        deliverables/     updated designs sent back by the BliphuB team

Plain JSON on disk keeps the app dependency-free and easy to back up
(just copy the `data/` folder).
"""

import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECTS_PATH = os.path.join(BASE_DIR, "data", "projects")

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v"}

STATUSES = ("draft", "submitted", "in_progress", "delivered")
REVISION_STATUSES = ("requested", "in_progress", "completed")

# The details the team needs. `hint` is used by the assistant to extract
# values from the chat; `required` fields must be filled before submitting.
BRIEF_FIELDS = [
    {"key": "client_name", "label": "Your name", "required": True,
     "multiline": False, "placeholder": "Full name",
     "hint": "the client's own name"},
    {"key": "email", "label": "Email", "required": True,
     "multiline": False, "placeholder": "name@company.com",
     "hint": "the client's email address"},
    {"key": "company", "label": "Company / brand", "required": False,
     "multiline": False, "placeholder": "Company or brand name",
     "hint": "the client's company or brand name"},
    {"key": "project_name", "label": "Project title", "required": True,
     "multiline": False, "placeholder": "e.g. Spring campaign visuals",
     "hint": "a short title for the project"},
    {"key": "project_type", "label": "Project type", "required": True,
     "multiline": False, "placeholder": "e.g. Logo, social media, video, website",
     "hint": "what kind of work is needed (logo, social media design, video, website, packaging...)"},
    {"key": "goals", "label": "Goals", "required": True,
     "multiline": True, "placeholder": "What should this project achieve?",
     "hint": "what the project should achieve"},
    {"key": "audience", "label": "Target audience", "required": False,
     "multiline": True, "placeholder": "Who is this for?",
     "hint": "who the work is aimed at"},
    {"key": "style", "label": "Style, mood & colours", "required": False,
     "multiline": True, "placeholder": "Look and feel, brand colours, references",
     "hint": "preferred look, mood, colours or brand style"},
    {"key": "deliverables", "label": "Deliverables & formats", "required": False,
     "multiline": True, "placeholder": "e.g. 3 Instagram posts, 1 video (16:9)",
     "hint": "what files/formats should be delivered"},
    {"key": "deadline", "label": "Deadline", "required": True,
     "multiline": False, "placeholder": "e.g. 30 Oct 2026",
     "hint": "when the client needs it delivered"},
    {"key": "notes", "label": "Additional notes", "required": False,
     "multiline": True, "placeholder": "Anything else the team should know",
     "hint": "any other requirements or notes"},
]
FIELD_KEYS = [f["key"] for f in BRIEF_FIELDS]
REQUIRED_KEYS = [f["key"] for f in BRIEF_FIELDS if f["required"]]
FIELD_LABELS = {f["key"]: f["label"] for f in BRIEF_FIELDS}

WELCOME = (
    "Welcome to BliphuB. I'll help you set up your project and collect "
    "everything the team needs.\n"
    "- Tell me what you'd like us to create\n"
    "- Attach your images and videos with the paperclip (logos, references, raw footage)\n"
    "- Request changes to a design any time under \"Design updates\"\n\n"
    "To start: what's your name, and what would you like us to work on?"
)

_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_lock = threading.RLock()


# ---------------------------------------------------------------- helpers
def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_id(pid):
    return bool(pid) and bool(_ID_RE.match(pid))


def project_dir(pid):
    return os.path.join(PROJECTS_PATH, pid)


def files_dir(pid):
    return os.path.join(project_dir(pid), "files")


def deliverables_dir(pid):
    return os.path.join(project_dir(pid), "deliverables")


def generated_dir(pid):
    return os.path.join(project_dir(pid), "generated")


def _json_path(pid):
    return os.path.join(project_dir(pid), "project.json")


def load(pid):
    if not valid_id(pid):
        return None
    try:
        with open(_json_path(pid), "r", encoding="utf-8") as fh:
            project = json.load(fh)
        project.setdefault("generations", [])  # projects created before AI generation
        return project
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save(project):
    project["updated"] = _now()
    path = _json_path(project["id"])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(project, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return project


def _require(pid):
    project = load(pid)
    if project is None:
        raise KeyError("Project not found.")
    return project


def _clean_name(name):
    name = os.path.basename(name or "file")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip() or "file"
    return name[:120]


def classify(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in IMAGE_EXT:
        return "image", ext
    if ext in VIDEO_EXT:
        return "video", ext
    return None, ext


# --------------------------------------------------------------- projects
def create_project():
    with _lock:
        pid = uuid.uuid4().hex
        os.makedirs(files_dir(pid), exist_ok=True)
        os.makedirs(deliverables_dir(pid), exist_ok=True)
        project = {
            "id": pid,
            "ref": pid[:8].upper(),
            "created": _now(),
            "updated": _now(),
            "status": "draft",
            "brief": {k: "" for k in FIELD_KEYS},
            "messages": [],
            "assets": [],
            "revisions": [],
            "deliverables": [],
            "generations": [],
        }
        project["messages"].append(
            {"id": uuid.uuid4().hex[:12], "role": "assistant",
             "content": WELCOME, "ts": _now(), "attachments": []}
        )
        return save(project)


def list_projects():
    rows = []
    if not os.path.isdir(PROJECTS_PATH):
        return rows
    for pid in os.listdir(PROJECTS_PATH):
        p = load(pid)
        if not p:
            continue
        brief = p.get("brief", {})
        rows.append({
            "id": p["id"],
            "ref": p.get("ref", p["id"][:8].upper()),
            "name": brief.get("project_name") or "Untitled project",
            "client": brief.get("client_name") or "",
            "email": brief.get("email") or "",
            "status": p.get("status", "draft"),
            "files": len(p.get("assets", [])),
            "open_updates": sum(
                1 for r in p.get("revisions", []) if r.get("status") != "completed"
            ),
            "updated": p.get("updated", ""),
            "created": p.get("created", ""),
        })
    rows.sort(key=lambda r: r["updated"], reverse=True)
    return rows


def set_status(pid, status):
    if status not in STATUSES:
        raise ValueError("Invalid status.")
    with _lock:
        p = _require(pid)
        p["status"] = status
        return save(p)


# --------------------------------------------------------------- messages
def add_message(pid, role, content, attachments=None):
    with _lock:
        p = _require(pid)
        msg = {
            "id": uuid.uuid4().hex[:12],
            "role": role,
            "content": content,
            "ts": _now(),
            "attachments": list(attachments or []),
        }
        p["messages"].append(msg)
        save(p)
        return msg


# ------------------------------------------------------------------ brief
def update_brief(pid, data):
    with _lock:
        p = _require(pid)
        for key in FIELD_KEYS:
            if key in data and isinstance(data[key], str):
                p["brief"][key] = data[key].strip()[:2000]
        save(p)
        return p["brief"]


def missing_required(project):
    return [k for k in REQUIRED_KEYS if not project["brief"].get(k, "").strip()]


def submit(pid):
    with _lock:
        p = _require(pid)
        missing = missing_required(p)
        if missing:
            raise ValueError(
                "Please complete: " + ", ".join(FIELD_LABELS[k] for k in missing) + "."
            )
        if p["status"] == "draft":
            p["status"] = "submitted"
        p["messages"].append({
            "id": uuid.uuid4().hex[:12], "role": "assistant", "ts": _now(),
            "attachments": [],
            "content": (
                f"Thank you, your project has been submitted (reference {p['ref']}). "
                "The BliphuB team will review your brief and files and reply here. "
                "You can keep adding files or request design updates at any time."
            ),
        })
        return save(p)


# ------------------------------------------------------------------ media
def _save_media(file_storage, folder):
    original = _clean_name(file_storage.filename)
    kind, ext = classify(original)
    if not kind:
        raise ValueError(
            f"'{original}' isn't supported. Please upload images "
            "(JPG, PNG, GIF, WebP) or videos (MP4, MOV, WebM)."
        )
    os.makedirs(folder, exist_ok=True)
    stored = f"{uuid.uuid4().hex[:16]}{ext}"
    dest = os.path.join(folder, stored)
    file_storage.save(dest)
    size = os.path.getsize(dest)
    if size == 0:
        os.remove(dest)
        raise ValueError(f"'{original}' is empty.")
    return {
        "id": uuid.uuid4().hex[:12],
        "name": original,
        "file": stored,
        "kind": kind,
        "size": size,
        "ts": _now(),
    }


def add_asset(pid, file_storage):
    with _lock:
        p = _require(pid)
        asset = _save_media(file_storage, files_dir(pid))
        p["assets"].append(asset)
        save(p)
        return asset


def add_asset_from_path(pid, src_path, name):
    """Register a file that already exists on disk (e.g. AI output) as a project asset."""
    import shutil
    kind, ext = classify(src_path)
    if not kind:
        raise ValueError("Unsupported generated file type.")
    with _lock:
        p = _require(pid)
        os.makedirs(files_dir(pid), exist_ok=True)
        stored = f"{uuid.uuid4().hex[:16]}{ext}"
        dest = os.path.join(files_dir(pid), stored)
        shutil.copyfile(src_path, dest)
        asset = {"id": uuid.uuid4().hex[:12], "name": _clean_name(name), "file": stored,
                 "kind": kind, "size": os.path.getsize(dest), "ts": _now()}
        p["assets"].append(asset)
        save(p)
        return asset


def delete_asset(pid, asset_id):
    with _lock:
        p = _require(pid)
        keep, removed = [], None
        for a in p["assets"]:
            if a["id"] == asset_id:
                removed = a
            else:
                keep.append(a)
        if not removed:
            return False
        path = os.path.join(files_dir(pid), removed["file"])
        if os.path.isfile(path):
            os.remove(path)
        p["assets"] = keep
        save(p)
        return True


# -------------------------------------------------------- update requests
def add_revision(pid, text, related_kind="", related_id="", attachments=None):
    with _lock:
        p = _require(pid)
        number = len(p["revisions"]) + 1
        rev = {
            "id": uuid.uuid4().hex[:12],
            "number": number,
            "text": text.strip()[:4000],
            "related": {"kind": related_kind, "id": related_id},
            "attachments": [
                a for a in (attachments or [])
                if any(x["id"] == a for x in p["assets"])
            ],
            "status": "requested",
            "team_reply": "",
            "ts": _now(),
        }
        p["revisions"].append(rev)
        p["messages"].append({
            "id": uuid.uuid4().hex[:12], "role": "assistant", "ts": _now(),
            "attachments": [],
            "content": (
                f"Design update #{number} has been logged and sent to the team. "
                "They'll reply here. Is there anything else to add, such as "
                "reference images or a new deadline?"
            ),
        })
        save(p)
        return rev


def update_revision(pid, revision_id, status=None, team_reply=None):
    with _lock:
        p = _require(pid)
        for rev in p["revisions"]:
            if rev["id"] != revision_id:
                continue
            if status is not None:
                if status not in REVISION_STATUSES:
                    raise ValueError("Invalid status.")
                rev["status"] = status
            if team_reply is not None:
                reply = team_reply.strip()[:4000]
                if reply and reply != rev.get("team_reply"):
                    p["messages"].append({
                        "id": uuid.uuid4().hex[:12], "role": "team", "ts": _now(),
                        "attachments": [],
                        "content": f"Update #{rev['number']}: {reply}",
                    })
                rev["team_reply"] = reply
            save(p)
            return rev
        raise KeyError("Update request not found.")


def _append_deliverable(p, item, note="", revision_id=""):
    """Attach a finished file to the project as a client-visible deliverable."""
    item["version"] = len(p["deliverables"]) + 1
    item["note"] = (note or "").strip()[:1000]
    item["revision_id"] = ""
    for rev in p["revisions"]:
        if rev["id"] == revision_id:
            item["revision_id"] = revision_id
            rev["status"] = "completed"
    p["deliverables"].append(item)
    text = f"New design delivered (version {item['version']}): {item['name']}."
    if item["note"]:
        text += f" {item['note']}"
    p["messages"].append({
        "id": uuid.uuid4().hex[:12], "role": "team", "ts": _now(),
        "attachments": [], "content": text,
    })
    save(p)
    return item


def add_deliverable(pid, file_storage, note="", revision_id=""):
    with _lock:
        p = _require(pid)
        item = _save_media(file_storage, deliverables_dir(pid))
        return _append_deliverable(p, item, note, revision_id)


# ------------------------------------------------------- AI generations
def add_generation(pid, kind, prompt, source_id, denoise=None):
    with _lock:
        p = _require(pid)
        gen = {
            "id": uuid.uuid4().hex[:12], "kind": kind, "prompt": prompt[:2000],
            "source_id": source_id, "denoise": denoise, "status": "running",
            "error": "", "file": "", "name": "", "ts": _now(), "sent": False,
        }
        p["generations"].append(gen)
        save(p)
        return gen


def update_generation(pid, gid, **fields):
    with _lock:
        p = _require(pid)
        for g in p["generations"]:
            if g["id"] == gid:
                g.update(fields)
                save(p)
                return g
        raise KeyError("Generation not found.")


def delete_generation(pid, gid):
    with _lock:
        p = _require(pid)
        keep = []
        for g in p["generations"]:
            if g["id"] == gid:
                path = os.path.join(generated_dir(pid), g.get("file") or "")
                if g.get("file") and os.path.isfile(path):
                    os.remove(path)
            else:
                keep.append(g)
        changed = len(keep) != len(p["generations"])
        p["generations"] = keep
        if changed:
            save(p)
        return changed


def send_generation(pid, gid, note="", revision_id=""):
    """Copy an approved generated file to deliverables so the client sees it."""
    with _lock:
        p = _require(pid)
        gen = next((g for g in p["generations"] if g["id"] == gid), None)
        if not gen or gen["status"] != "done" or not gen["file"]:
            raise ValueError("This generation isn't ready to send.")
        src = os.path.join(generated_dir(pid), gen["file"])
        if not os.path.isfile(src):
            raise ValueError("The generated file is missing.")
        kind, ext = classify(gen["file"])
        stored = f"{uuid.uuid4().hex[:16]}{ext}"
        os.makedirs(deliverables_dir(pid), exist_ok=True)
        shutil.copyfile(src, os.path.join(deliverables_dir(pid), stored))
        item = {
            "id": uuid.uuid4().hex[:12], "name": gen["name"] or gen["file"],
            "file": stored, "kind": kind,
            "size": os.path.getsize(src), "ts": _now(),
        }
        gen["sent"] = True
        return _append_deliverable(p, item, note, revision_id)


def fail_stale_generations():
    """On startup, jobs still marked running were interrupted by a restart."""
    if not os.path.isdir(PROJECTS_PATH):
        return
    for pid in os.listdir(PROJECTS_PATH):
        p = load(pid)
        if p and any(g["status"] == "running" for g in p["generations"]):
            with _lock:
                p = load(pid)
                for g in p["generations"]:
                    if g["status"] == "running":
                        g["status"] = "error"
                        g["error"] = "Interrupted: the app was restarted."
                save(p)
