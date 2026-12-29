"""
BliphuB project assistant
-------------------------
Runs the client conversation:
  * asks for the project details that are still missing (one or two at a time)
  * reacts to uploaded images / videos and asks what they are for
  * collects the details of design-update requests
  * answers questions about BliphuB from the knowledge base (RAG)

Everything runs locally through Ollama. For image understanding, set
VISION_MODEL (e.g. llama3.2-vision or llava) in .env; without it the
assistant still sees file names and types and asks the client about them.
"""

import base64
import json
import os
import re

import generator
import rag_core  # loads .env
import store

AUTO_FILL = os.getenv("AUTO_FILL_BRIEF", "true").strip().lower() not in ("0", "false", "no")
VISION_MODEL = os.getenv("VISION_MODEL", "").strip()
MAX_VISION_BYTES = 6 * 1024 * 1024
HISTORY_LIMIT = 12
CHAT_GENERATION = os.getenv("CHAT_GENERATION", "false").strip().lower() in ("1", "true", "yes")
_GEN_CMD = re.compile(r"^\s*/(image|video|edit)\s+(.+)", re.I | re.S)

SYSTEM_PROMPT = """You are the BliphuB Project Assistant, the first point of contact for BliphuB clients. Your tone is professional, warm and concise.

Your job:
1. Collect the project details the team needs (see MISSING DETAILS). Ask for at most TWO missing details per reply, starting with the first ones listed. Never ask again for anything already in CURRENT BRIEF.
2. When the client uploads images or videos, acknowledge them by file name and ask what each is for (logo, reference, current design, raw footage...) and anything the team should know about them.
3. When the client wants changes to an existing design, ask which design or file, exactly what should change, and any reference. Tell them they can also log it formally under the "Design updates" tab.
4. When every required detail is collected, tell the client to review the "Project brief" tab and press "Submit to team".

Rules:
- For facts about BliphuB (services, prices, timelines) use only the KNOWLEDGE BASE excerpts. If they don't cover it, say the team will confirm. Never invent prices, dates or commitments.
- Keep replies under 90 words. No headings. Short sentences. Use "- " bullets only when listing.
- Reply in the client's language (Arabic or English)."""

EXTRACT_PROMPT = (
    "You extract project-brief details from a client's chat message. "
    "Return ONLY a JSON object. Include a key only if the client's message "
    "clearly and explicitly provides that value; otherwise leave the key out. "
    "Never guess or invent values. Keep the client's own wording and language. "
    "Possible keys:\n{keys}"
)

_EMPTY = {"", "null", "none", "n/a", "na", "unknown", "not provided", "not specified"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


# ------------------------------------------------------------ brief fill
def extract_brief_updates(project, user_message):
    """Best-effort: pull explicit brief details out of the client's message."""
    brief = project["brief"]
    missing = [f for f in store.BRIEF_FIELDS if not brief.get(f["key"], "").strip()]
    if not missing or len(user_message.strip()) < 2:
        return {}

    last_bot = ""
    for m in reversed(project["messages"][:-1]):
        if m["role"] in ("assistant", "team"):
            last_bot = m["content"]
            break

    keys = "\n".join(f'- {f["key"]}: {f["hint"]}' for f in missing)
    raw = rag_core.chat(
        [
            {"role": "system", "content": EXTRACT_PROMPT.format(keys=keys)},
            {
                "role": "user",
                "content": f"Assistant's previous question:\n{last_bot}\n\n"
                           f"Client's message:\n{user_message}",
            },
        ],
        fmt="json",
        temperature=0,
    )
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}

    updates = {}
    allowed = {f["key"] for f in missing}
    for key, value in data.items():
        if key not in allowed or not isinstance(value, str):
            continue
        value = value.strip()[:500]
        if value.lower() in _EMPTY:
            continue
        if key == "email":
            found = _EMAIL.search(user_message)
            if not found:
                continue
            value = found.group(0)
        updates[key] = value
    return updates


# --------------------------------------------------------- prompt pieces
def knowledge_context(question, k=3):
    try:
        hits = rag_core.retrieve(question, k=k)
    except Exception:
        return ""
    return "\n\n".join(f"[{h['source']}]\n{h['text']}" for h in hits)


def build_system_prompt(project, kb_context):
    brief = project["brief"]
    have = [
        f"- {f['label']}: {brief[f['key']]}"
        for f in store.BRIEF_FIELDS if brief.get(f["key"], "").strip()
    ]
    missing_req = [f["label"] for f in store.BRIEF_FIELDS
                   if f["required"] and not brief.get(f["key"], "").strip()]
    missing_opt = [f["label"] for f in store.BRIEF_FIELDS
                   if not f["required"] and not brief.get(f["key"], "").strip()]
    files = [f"- {a['name']} ({a['kind']})" for a in project["assets"][-12:]]
    open_updates = [
        f"- #{r['number']} ({r['status']}): {r['text'][:140]}"
        for r in project["revisions"] if r["status"] != "completed"
    ]

    parts = [SYSTEM_PROMPT]
    parts.append("CURRENT BRIEF:\n" + ("\n".join(have) if have else "(nothing collected yet)"))
    parts.append(
        "MISSING DETAILS (required first):\n"
        + (", ".join(missing_req + missing_opt) if (missing_req or missing_opt)
           else "(none, the brief is complete)")
    )
    parts.append("UPLOADED FILES:\n" + ("\n".join(files) if files else "(none yet)"))
    if open_updates:
        parts.append("OPEN DESIGN UPDATE REQUESTS:\n" + "\n".join(open_updates))
    parts.append("PROJECT STATUS: " + project["status"])
    parts.append("KNOWLEDGE BASE:\n" + (kb_context or "(no relevant excerpts)"))
    return "\n\n".join(parts)


def _llm_text(message, assets_by_id):
    """Message text as the model should see it (with attachment notes)."""
    text = message.get("content", "")
    atts = [assets_by_id[a] for a in message.get("attachments", []) if a in assets_by_id]
    if atts:
        names = ", ".join(f"{a['name']} ({a['kind']})" for a in atts)
        note = f"[Client attached: {names}]"
        text = f"{text}\n{note}" if text else note
    return text or "(empty message)"


def _history(project):
    assets = {a["id"]: a for a in project["assets"]}
    out = []
    for m in project["messages"][-HISTORY_LIMIT:]:
        role = "user" if m["role"] == "user" else "assistant"
        out.append({"role": role, "content": _llm_text(m, assets)})
    return out


def _vision_images(project, attachment_ids):
    if not VISION_MODEL:
        return []
    images = []
    for a in project["assets"]:
        if a["id"] in attachment_ids and a["kind"] == "image":
            path = os.path.join(store.files_dir(project["id"]), a["file"])
            if os.path.isfile(path) and os.path.getsize(path) <= MAX_VISION_BYTES:
                with open(path, "rb") as fh:
                    images.append(base64.b64encode(fh.read()).decode("ascii"))
        if len(images) >= 3:
            break
    return images


# ----------------------------------------------------------------- entry
def handle_chat(pid, text, attachment_ids):
    """Store the client's message, then generate and store the reply."""
    project = store.load(pid)
    known = {a["id"] for a in project["assets"]}
    attachment_ids = [a for a in attachment_ids if a in known]

    store.add_message(pid, "user", text, attachment_ids)
    project = store.load(pid)

    cmd = _GEN_CMD.match(text) if CHAT_GENERATION else None
    if cmd:
        return _handle_generation(pid, project, cmd.group(1).lower(), cmd.group(2).strip(), attachment_ids)

    filled = []
    if AUTO_FILL and text:
        try:
            updates = extract_brief_updates(project, text)
        except RuntimeError:
            raise
        except Exception:
            updates = {}
        if updates:
            store.update_brief(pid, updates)
            filled = list(updates)
            project = store.load(pid)

    system = build_system_prompt(project, knowledge_context(text or "BliphuB services"))
    messages = [{"role": "system", "content": system}] + _history(project)

    images = _vision_images(project, attachment_ids)
    model = None
    if images:
        messages[-1]["images"] = images
        model = VISION_MODEL

    answer = rag_core.chat(messages, model=model).strip()
    store.add_message(pid, "assistant", answer)
    return {"project": store.load(pid), "filled": filled}


def _handle_generation(pid, project, what, prompt, attachment_ids):
    """/image <prompt> -> text-to-image.  /video <prompt> -> animates the newest uploaded image."""
    try:
        imgs0 = [x for x in project["assets"] if x["kind"] == "image"]
        attached = [x for x in imgs0 if x["id"] in attachment_ids]
        if what == "edit" or (what == "image" and attached):
            if not imgs0:
                raise generator.GenerationError("Attach or upload an image first, then use /edit.")
            kind, label = "image", "design"
            fdir = store.files_dir(pid)
            if not attached:
                source = os.path.join(fdir, imgs0[-1]["file"])  # newest image (incl. last generated)
            else:
                chosen = list(attached)
                others = [x for x in imgs0 if x["id"] not in attachment_ids]
                # "image 0 = previous design, image 1 = attached" when the prompt refers to an earlier image
                if others and re.search(r"image\s*[0-3]|above|upper|previous|last|earlier", prompt, re.I):
                    chosen = [others[-1]] + chosen
                source = [os.path.join(fdir, x["file"]) for x in chosen[:4]]
        elif what == "image":
            kind, source, label = "txt2img", None, "design"
        else:
            kind, label = "video", "video"
            imgs = [a for a in project["assets"] if a["kind"] == "image"]
            pick = [a for a in imgs if a["id"] in attachment_ids] or imgs
            if not pick:
                raise generator.GenerationError("Attach or upload an image first, then use /video.")
            source = os.path.join(store.files_dir(pid), pick[-1]["file"])
        gdir = store.generated_dir(pid)
        stem = f"chat_{os.urandom(4).hex()}"
        fname = generator.generate_blocking(kind, prompt, source, gdir, stem)
        asset = store.add_asset_from_path(pid, os.path.join(gdir, fname), f"{label}_{stem[5:]}{os.path.splitext(fname)[1]}")
        store.add_message(pid, "assistant", f"Here is your {label}. Tell me what to change.", [asset["id"]])
    except (generator.GenerationError, ValueError) as e:
        store.add_message(pid, "assistant", f"I couldn't generate that: {e}")
    return {"project": store.load(pid), "filled": []}