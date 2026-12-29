"""
BliphuB AI workspace
====================
The "one box" that colleagues type into. It understands the request, routes it
to the best available tool, and returns a normal chat answer, a design, or a
finished promo video.

Modes
  auto     - detect intent (text / design / video / council / meta ads)
  design   - image generation, with optional reference images
  video    - script + AI images + free voiceover + local MP4 render
  council  - ask several AI models, merge into one superior answer
  ads      - Meta Ads strategist using the live account numbers
  text     - force a normal answer (used by Telegram for plain messages)

Every provider failure is handled: the router falls back, and if everything is
down the user gets a clear explanation in the chat instead of an error page.
"""

import base64
import json
import logging
import os
import re
import shutil
import time
import traceback
import uuid

import company
import meta_ads
import providers
import video_maker

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AI_FILES_DIR = company.AI_FILES_DIR
TMP_DIR = os.path.join(BASE_DIR, "data", "tmp")
MAX_ATTACH_MB = int(os.getenv("AI_MAX_UPLOAD_MB", "20"))
MAX_IMAGES = 4

log = logging.getLogger("bliphub.ai")

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v"}

ASPECTS = {
    "square": {"image": (1024, 1024), "video": (1080, 1080), "label": "Square 1:1"},
    "portrait": {"image": (1024, 1536), "video": (1080, 1920), "label": "Portrait 9:16"},
    "landscape": {"image": (1536, 1024), "video": (1920, 1080), "label": "Landscape 16:9"},
}

_ARABIC = re.compile(r"[\u0600-\u06FF]")


def _today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%A, %d %B %Y")


# ------------------------------------------------------------------ files
def ai_file_path(file_rec):
    if not file_rec:
        return None
    return os.path.join(AI_FILES_DIR, file_rec["filename"])


def save_bytes(uid, data, ext, name):
    ext = ext if ext.startswith(".") else "." + ext
    fid = uuid.uuid4().hex[:16]
    filename = fid + ext
    os.makedirs(AI_FILES_DIR, exist_ok=True)
    path = os.path.join(AI_FILES_DIR, filename)
    with open(path, "wb") as fh:
        fh.write(data)
    kind = "image" if ext.lower() in IMAGE_EXT else ("video" if ext.lower() in VIDEO_EXT else "file")
    if ext.lower() == ".webp":
        kind = "animation"
    rec = company.add_ai_file(uid, filename, name, kind, len(data))
    return rec


def _save_from_path(uid, path, name):
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as fh:
        data = fh.read()
    return save_bytes(uid, data, ext, name)


def save_upload(uid, file_storage):
    filename = os.path.basename(file_storage.filename or "file")
    ext = os.path.splitext(filename)[1].lower()
    if ext not in IMAGE_EXT and ext not in VIDEO_EXT:
        raise ValueError("Attach an image (JPG, PNG, WebP, GIF) or a video (MP4, MOV, WebM).")
    os.makedirs(TMP_DIR, exist_ok=True)
    temp = os.path.join(TMP_DIR, f"up_{uuid.uuid4().hex[:12]}{ext}")
    file_storage.save(temp)
    size = os.path.getsize(temp)
    try:
        if size == 0:
            raise ValueError("That file is empty.")
        if size > MAX_ATTACH_MB * 1024 * 1024:
            raise ValueError(f"Attachments are limited to {MAX_ATTACH_MB} MB each.")
        with open(temp, "rb") as fh:
            data = fh.read()
        return save_bytes(uid, data, ext, filename)
    finally:
        try:
            os.remove(temp)
        except OSError:
            pass


def _asset(rec):
    return {"id": rec["id"], "name": rec["name"], "kind": rec["kind"], "size": rec["size"],
            "url": f"/api/ai/files/{rec['id']}"}


def _attachment_paths(uid, attachment_ids):
    paths = []
    for fid in attachment_ids or []:
        rec = company.get_ai_file(fid)
        if not rec or rec["user_id"] != uid:
            continue
        path = ai_file_path(rec)
        if path and os.path.isfile(path):
            paths.append((rec, path))
    return paths


def _vision_images(attachments):
    images = []
    for rec, path in attachments:
        if rec["kind"] != "image":
            continue
        try:
            if os.path.getsize(path) > 6 * 1024 * 1024:
                continue
            with open(path, "rb") as fh:
                raw = fh.read()
            ext = os.path.splitext(path)[1].lower()
            if ext in (".jpg", ".jpeg"):
                images.append(base64.b64encode(raw).decode("ascii"))
            else:
                from PIL import Image
                import io
                with Image.open(path) as im:
                    im = im.convert("RGB")
                    buf = io.BytesIO()
                    im.save(buf, "JPEG", quality=90)
                images.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        except Exception:
            continue
        if len(images) >= MAX_IMAGES:
            break
    return images


# --------------------------------------------------------------- prompts
_KB_NEG_UNTIL = 0.0


def _knowledge(question, timeout=None):
    """Knowledge-base context with a hard deadline (a broken embedder must not
    freeze the chat). Returns '' when the index is empty, slow or unavailable;
    remembers that for a while so every message stays fast."""
    global _KB_NEG_UNTIL
    timeout = float(os.getenv("HUB_KB_TIMEOUT", "6")) if timeout is None else timeout
    if not question or timeout <= 0 or time.time() < _KB_NEG_UNTIL:
        return ""
    try:
        import rag_core  # imported lazily: heavy optional dependency
    except Exception:
        return ""
    box = {}

    def work():
        try:
            hits = rag_core.retrieve(question, k=3)
            box["value"] = "\n\n".join(f"[{h['source']}]\n{h['text']}" for h in hits)
        except Exception:
            box["value"] = ""

    import threading
    thread = threading.Thread(target=work, name="kb-retrieve", daemon=True)
    thread.start()
    thread.join(timeout)
    value = box.get("value", "")
    if not value:
        retry = max(60, int(os.getenv("HUB_KB_RETRY", "600")))
        _KB_NEG_UNTIL = time.time() + retry
    return value


def _system_prompt(user, kb=""):
    parts = [
        "You are BliphuB Hub AI, the private AI assistant for BliphuB's team. "
        "BliphuB is a creative and marketing company; the people here work on design, "
        "video, social media and paid ads for clients.",
        f"Today is {_today()}.",
        f"The person you are helping is {user['name']} ({user['role']}"
        + (f", {user['title']}" if user.get("title") else "") + ").",
        "How to answer: be direct, practical and specific. Use the company knowledge base when "
        "relevant. If something is unknown or you cannot verify it, say so instead of inventing it. "
        "Reply in the language the person used (Arabic or English). Keep most answers between "
        "120 and 350 words unless they ask for depth. Use short paragraphs, '- ' bullets and "
        "**bold** lead-ins. Never output raw HTML or code fences unless asked for code.",
        "You cannot browse the live internet. For real-time facts (prices, news, ad performance) "
        "say what data is missing. Meta Ads numbers, when provided below, are real and recent.",
    ]
    if kb:
        parts.append("COMPANY KNOWLEDGE BASE (use if relevant, cite the source name):\n" + kb)
    return "\n\n".join(parts)


def _history(thread_id, limit=12):
    msgs = company.ai_messages(thread_id, limit=200)[-limit:]
    out = []
    for m in msgs[:-1] if msgs else []:
        role = "assistant" if m["role"] == "assistant" else "user"
        content = m["content"]
        if m.get("attachments"):
            names = ", ".join(a.get("name", "file") for a in m["attachments"])
            content += f"\n[attached: {names}]"
        out.append({"role": role, "content": content[:4000]})
    return out


def _meta_snapshot_text(date_preset, max_campaigns=12):
    try:
        acct = meta_ads.account_info()
        ov = meta_ads.overview(date_preset)
        camps = meta_ads.campaigns(date_preset, limit=60)
    except Exception as e:
        return "", {"error": str(e)}
    lines = [f"Live Meta Ads account: {acct['name']} ({acct['id']}) · {acct['currency']} · {acct['status_label']}",
             f"Date range: {date_preset}",
             "Account overview: " + json.dumps({k: ov[k] for k in (
                 "spend", "impressions", "clicks", "ctr", "cpc", "cpm", "results",
                 "results_label", "purchases", "purchase_value", "roas", "frequency")}, ensure_ascii=False)]
    for c in camps["campaigns"][:max_campaigns]:
        lines.append("- " + json.dumps({
            "name": c["name"], "status": c.get("effective_status") or c["status"],
            "budget": c["budget"], "spend": c["spend"], "clicks": c["clicks"], "ctr": c["ctr"],
            "cpc": c["cpc"], "results": c["results"], "results_label": c["results_label"],
            "roas": c["roas"]}, ensure_ascii=False))
    return "\n".join(lines), {"account": acct, "overview": ov,
                              "campaign_count": len(camps["campaigns"])}


# ---------------------------------------------------------------- design
def _design(user, text, attachments, aspect, count, image_model=None):
    width, height = ASPECTS.get(aspect, ASPECTS["square"])["image"]
    refs = [path for rec, path in attachments if rec["kind"] == "image"][:3]
    prompt = text.strip()
    if not prompt:
        prompt = ("Create a polished, professional design based on the attached reference. "
                  "Keep the brand colours and style, improve the composition and make it ad-ready.")
    count = max(1, min(3, int(count or 1)))
    files, attempts, used = [], [], []
    for i in range(count):
        try:
            result = providers.generate_image(
                prompt if count == 1 else f"{prompt} (variation {i + 1} of {count})",
                width=width, height=height, refs=refs, task="design", explicit=image_model)
            name = f"design_{uuid.uuid4().hex[:6]}{result['ext']}"
            rec = save_bytes(user["id"], result["data"], result["ext"], name)
            files.append(_asset(rec))
            used.append(result)
            attempts.extend(result.get("attempts", []))
        except providers.RouterError as e:
            attempts.append({"provider": "router", "error": str(e)})
            break
    if not files:
        errors = "; ".join(f"{a.get('provider_label', a.get('provider'))}: {a['error']}"
                           for a in attempts[:3] if a.get("error"))
        raise providers.RouterError("I couldn't create the design. " + (errors or "No image model available."))
    first = used[0]
    via = f"**{first['provider_label']}**"
    extra = ""
    if len(files) > 1:
        extra = f" ({len(files)} variations)"
    note = ""
    if first.get("attempts"):
        note = " I fell back to another model because the first choice failed."
    body = (f"Here is your design{extra} — created with {via}"
            f"{' · free' if first.get('free') else ''}.{note}\n\n"
            "Want a different style, colours or text? Tell me what to change, "
            "or attach a reference image and ask for an edit.")
    return {"content": body, "attachments": files, "provider": first["provider_label"],
            "model": first["model"], "task": "design",
            "meta": {"prompt": prompt, "attempts": attempts,
                     "providers": [u["provider"] for u in used]}}


# ----------------------------------------------------------------- video
_PLAN_SYSTEM = """You are a short-form ad director for BliphuB. Return ONLY a JSON object:
{
  "title": "short internal title",
  "scenes": [
    {"caption": "on-screen text, max 8 words", "image_prompt": "detailed visual prompt, no text in image"}
  ],
  "cta": "2-4 word call to action"
}
Use 3 scenes. Captions must be in the same language as the request (Arabic or English).
image_prompt must describe a photorealistic or premium graphic visual with room for text.
No markdown, no code fences, only the JSON object."""


def _fallback_plan(text, arabic):
    base = text.strip()
    if arabic:
        return {"title": base[:50],
                "scenes": [
                    {"caption": base[:38], "image_prompt": f"لقطة افتتاحية احترافية تعبر عن: {base}. إضاءة سينمائية، ألوان فاخرة، مساحة للنص"},
                    {"caption": "جودة تستحق المشاركة", "image_prompt": f"مشهد تفصيلي قريب يعبر عن: {base}. تصوير احترافي، خلفية نظيفة"},
                    {"caption": "جاهز للانطلاق", "image_prompt": f"مشهد ختامي ملهم يعبر عن: {base}. تكوين متوازن، مساحة للنص"}],
                "cta": "اعرف أكثر"}
    return {"title": base[:50],
            "scenes": [
                {"caption": base[:42], "image_prompt": f"Premium opening advert visual about: {base}. Cinematic light, rich colours, clean space for text"},
                {"caption": "Made to stand out", "image_prompt": f"Close-up detail shot representing: {base}. Professional product photography, clean background"},
                {"caption": "Ready when you are", "image_prompt": f"Inspiring closing advert visual about: {base}. Balanced composition, space for text"}],
            "cta": "Learn more"}


def _parse_json_object(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.M)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except Exception:
        return None


def _scene_plan(text, aspect, user):
    arabic = bool(_ARABIC.search(text))
    plan = None
    try:
        messages = [
            {"role": "system", "content": _PLAN_SYSTEM},
            {"role": "user", "content": f"Request from {user['name']}:\n{text.strip()}\n\n"
                                        f"Aspect ratio: {ASPECTS.get(aspect, ASPECTS['square'])['label']}. "
                                        f"Language: {'Arabic' if arabic else 'English'}."},
        ]
        result = providers.chat(messages, task="creative", max_tokens=900, temperature=0.8, timeout=90)
        plan = _parse_json_object(result["text"])
        plan_provider = {"provider_label": result["provider_label"], "provider": result["provider"],
                         "model": result["model"], "free": result["free"]}
    except Exception:
        plan_provider = None
    if not isinstance(plan, dict):
        plan, plan_provider = _fallback_plan(text, arabic), None
    scenes = plan.get("scenes")
    clean = []
    if isinstance(scenes, list):
        for s in scenes[:4]:
            if isinstance(s, dict):
                cap = str(s.get("caption") or "").strip()
                ip = str(s.get("image_prompt") or s.get("prompt") or "").strip()
                if ip:
                    clean.append({"caption": cap[:90], "image_prompt": ip[:900]})
    if len(clean) < 2:
        fallback = _fallback_plan(text, arabic)
        clean = fallback["scenes"]
    cta = str(plan.get("cta") or "").strip()[:30] or ("اعرف أكثر" if arabic else "Learn more")
    title = str(plan.get("title") or text[:60]).strip()[:70]
    return {"title": title, "scenes": clean[:3], "cta": cta,
            "language": "ar" if arabic else "en", "plan_provider": plan_provider}


def _video(user, text, attachments, aspect, image_model=None):
    size = ASPECTS.get(aspect, ASPECTS["portrait"])["video"]
    img_w, img_h = ASPECTS.get(aspect, ASPECTS["portrait"])["image"]
    ref_images = [path for rec, path in attachments if rec["kind"] == "image"]
    plan = _scene_plan(text or "A short, punchy brand advert", aspect, user)
    scenes = plan["scenes"]
    image_files = []
    attempts = []
    image_used = []

    # User-supplied images become scenes directly (up to 3).
    for path in ref_images[:3]:
        image_files.append(path)

    needed = max(1, 3 - len(image_files))
    for i in range(needed):
        scene = scenes[i % len(scenes)]
        try:
            result = providers.generate_image(
                scene["image_prompt"], width=img_w, height=img_h,
                refs=ref_images[:1] or None, task="ad_creative", explicit=image_model)
            path = os.path.join(TMP_DIR, f"scene_{uuid.uuid4().hex[:10]}{result['ext']}")
            os.makedirs(TMP_DIR, exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(result["data"])
            image_files.append(path)
            image_used.append(result)
            attempts.extend(result.get("attempts", []))
        except providers.RouterError as e:
            attempts.append({"provider": "router", "error": str(e)})

    if not image_files:
        raise providers.RouterError("I couldn't create the video images. "
                                    "Add a free image model in Connections and try again.")
    captions = [scenes[i % len(scenes)]["caption"] for i in range(len(image_files))]

    out_base = os.path.join(TMP_DIR, f"video_{uuid.uuid4().hex[:10]}")
    try:
        result = video_maker.make_promo_video(
            image_files, out_base + ".mp4", scenes=captions, cta=plan["cta"],
            size=size, use_voice=True)
        ext = os.path.splitext(result["path"])[1]
        try:
            with open(result["path"], "rb") as fh:
                payload = fh.read()
            final = save_bytes(user["id"], payload, ext, f"promo_{uuid.uuid4().hex[:6]}{ext}")
        except Exception as e:
            raise video_maker.VideoError(f"Could not save the rendered video: {e}")
    finally:
        for path in image_files:
            if path and os.path.isdir(TMP_DIR) and os.path.abspath(path).startswith(os.path.abspath(TMP_DIR)):
                try:
                    os.remove(path)
                except OSError:
                    pass
        for path in (out_base + ".mp4", out_base + ".webp"):
            try:
                os.remove(path)
            except OSError:
                pass

    used_provider = image_used[0]["provider_label"] if image_used else "your uploaded images"
    lines = [
        f"Your promo video is ready — **{size[0]}×{size[1]}**"
        + (f", with free AI voiceover" if result["voiceover"] else "")
        + f". Scenes created with {used_provider} and assembled in BliphuB Video Studio.",
        f"Scenes: " + " → ".join(f"“{c}”" for c in captions if c) if any(captions) else "",
        "Want a different style, longer video or another voice? Tell me and I'll redo it.",
    ]
    if result.get("warning"):
        lines.append(f"Note: {result['warning']}")
    content = "\n\n".join(x for x in lines if x)
    return {"content": content, "attachments": [_asset(final)],
            "provider": "BliphuB Video Studio",
            "model": f"{result['engine']} · {size[0]}x{size[1]}",
            "task": "video",
            "meta": {"plan": plan, "engine": result, "attempts": attempts,
                     "voiceover": result["voiceover"], "fallback": result["fallback"]}}


# ---------------------------------------------------------------- council
def _council(user, text, attachments, task, model=None):
    kb = _knowledge(text)
    messages = [{"role": "system", "content": _system_prompt(user, kb)},
                {"role": "user", "content": text}]
    images = _vision_images(attachments)
    if images:
        messages[-1]["images"] = images
    result = providers.council(messages, task=task)
    names = " + ".join(o["provider_label"] for o in result.get("opinions", []))
    content = result["text"]
    if result.get("opinions"):
        content += f"\n\nAI council: {names}."
    return {"content": content, "attachments": [],
            "provider": result["provider_label"], "model": result["model"],
            "task": "council",
            "meta": {"opinions": [{k: o[k] for k in ("provider", "provider_label", "model", "free")}
                                  for o in result.get("opinions", [])],
                     "note": result.get("council_note", ""), "attempts": result.get("attempts", [])}}


# ------------------------------------------------------------------ ads
def _ads(user, text, date_preset="last_7d", model=None):
    if meta_ads.configured():
        try:
            result = meta_ads.advice(text, date_preset, user)
            return {"content": result["answer"], "attachments": [],
                    "provider": result["provider_label"], "model": result["model"],
                    "task": "ads", "meta": {"live": True,
                                            "campaigns": len(result["snapshot"]["campaigns"]),
                                            "attempts": result.get("attempts", [])}}
        except Exception as e:
            live_note = f"I couldn't read the live Meta account ({e}). Answering from general best practice instead.\n\n"
    else:
        live_note = ("Meta Ads isn't connected yet (add META_ACCESS_TOKEN and META_AD_ACCOUNT_ID in "
                     "Connections for live numbers). Answering from best practice for now.\n\n")
    kb = _knowledge(text)
    system = _system_prompt(user, kb) + (
        "\n\nYou are also BliphuB's senior Meta Ads strategist. Give a concrete diagnosis, then "
        "3-6 prioritised actions with expected effect. No live account data is attached.")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    result = providers.chat(messages, task="strategy", explicit=model, max_tokens=1200, timeout=100)
    return {"content": live_note + result["text"], "attachments": [],
            "provider": result["provider_label"], "model": result["model"],
            "task": "ads", "meta": {"live": False, "attempts": result.get("attempts", [])}}


# ------------------------------------------------------------- main entry
_COMMANDS = re.compile(r"^\s*/(design|image|img|video|reel|best|council|ads|text|help)\b\s*", re.I)


def handle(user, text, mode="auto", thread_id=None, attachment_ids=None,
           aspect="square", count=1, model=None, date_preset="last_7d", channel="web"):
    """Run one turn of the AI workspace. Returns dict with the saved messages."""
    if not user or not user.get("active"):
        raise PermissionError("Account is not active.")
    uid = user["id"]
    raw_text = (text or "").strip()[:8000]
    text = raw_text
    attachments = _attachment_paths(uid, attachment_ids)
    if not text and not attachments:
        raise ValueError("Write a message first.")

    command = _COMMANDS.match(text)
    if command:
        cmd = command.group(1).lower()
        text = text[command.end():].strip()
        mode = {"design": "design", "image": "design", "img": "design",
                "video": "video", "reel": "video", "best": "council", "council": "council",
                "ads": "ads", "help": "help", "text": "text"}.get(cmd, mode)
    if not text and not attachments and mode != "help":
        raise ValueError("Write a message first.")

    thread = company.get_or_create_ai_thread(uid, thread_id)
    user_rec = company.add_ai_message(
        thread["id"], "user", text or raw_text or "(attachment)",
        task=mode, attachments=[_asset(rec) for rec, _ in attachments])

    if mode == "help":
        answer = {
            "content": "**How to use BliphuB AI**\n\n"
                       "- Type normally for questions, strategy, copy or analysis.\n"
                       "- `/design` + a description creates an image (attach references to edit).\n"
                       "- `/video` + a description creates a vertical promo video with voiceover.\n"
                       "- `/best` asks several AI models and merges the strongest answer.\n"
                       "- `/ads` gives advice using the live Meta Ads account (if connected).\n\n"
                       "Auto mode picks the best route for you. You can also choose a mode in the composer.",
            "attachments": [], "provider": "", "model": "", "task": "help", "meta": {}}
        return _finish(thread, answer, user_rec)

    intent = mode
    if mode == "auto":
        detected = providers.classify_request(text, has_images=bool(attachments))
        intent = {"image": "design", "video": "video", "council": "council",
                  "ads": "ads", "text": "text"}.get(detected, "text")

    try:
        if intent == "design":
            answer = _design(user, text, attachments, aspect, count)
        elif intent == "video":
            answer = _video(user, text, attachments, aspect)
        elif intent == "council":
            answer = _council(user, text, attachments, providers.route_task(text), model=model)
        elif intent == "ads":
            answer = _ads(user, text, date_preset, model=model)
        else:
            kb = _knowledge(text)
            messages = [{"role": "system", "content": _system_prompt(user, kb)}]
            messages += _history(thread["id"])
            messages.append({"role": "user", "content": text or "Describe the attached file."})
            images = _vision_images(attachments)
            if images:
                messages[-1]["images"] = images
            task = providers.route_task(text)
            result = providers.chat(messages, task=task, need_vision=bool(images),
                                    explicit=model or None, max_tokens=1500, timeout=100)
            answer = {"content": result["text"], "attachments": [],
                      "provider": result["provider_label"], "model": result["model"],
                      "task": result["task"], "meta": {"attempts": result.get("attempts", [])}}
    except providers.RouterError as e:
        answer = _error_answer(f"I couldn't reach an AI model.\n\n{e}")
    except video_maker.VideoError as e:
        answer = _error_answer(f"The video could not be rendered: {e}")
    except meta_ads.MetaError as e:
        answer = _error_answer(f"Meta Ads: {e}")
    except Exception as e:
        log.error("AI workspace error: %s\n%s", e, traceback.format_exc())
        answer = _error_answer("Something unexpected went wrong while handling that. "
                               "Please try again — if it keeps happening, check the app window for details.")
    return _finish(thread, answer, user_rec)


def _error_answer(message):
    return {"content": message + "\n\nTip: open **Connections** to check which free AI models are connected.",
            "attachments": [], "provider": "", "model": "", "task": "error", "meta": {}}


def _finish(thread, answer, user_rec):
    msg = company.add_ai_message(
        thread["id"], "assistant", answer["content"],
        provider=answer.get("provider", ""), model=answer.get("model", ""),
        task=answer.get("task", ""), attachments=answer.get("attachments", []))
    return {"thread": company.get_ai_thread(thread["user_id"], thread["id"]),
            "user_message": user_rec, "message": msg,
            "provider": answer.get("provider", ""), "model": answer.get("model", ""),
            "task": answer.get("task", ""), "meta": answer.get("meta", {})}


def telegram_thread(uid):
    for t in company.list_ai_threads(uid, limit=50):
        if t["title"] == "Telegram":
            return t
    return company.create_ai_thread(uid, "Telegram")


def cleanup_temp():
    """Remove stale temp render files older than a day."""
    import time
    if not os.path.isdir(TMP_DIR):
        return
    cutoff = time.time() - 86400
    for name in os.listdir(TMP_DIR):
        path = os.path.join(TMP_DIR, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
            elif os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass
