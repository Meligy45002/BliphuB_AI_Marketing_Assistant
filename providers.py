"""
BliphuB multi-model AI router
=============================
One place that knows about every AI provider the company has connected and
picks the best *available* one for each task:

  * text: Gemini, Groq, OpenRouter, Mistral, Cerebras, GitHub Models,
          Cloudflare Workers AI, local Ollama, plus OpenAI / Anthropic when paid use is allowed
  * images: Gemini image, Cloudflare FLUX, Hugging Face, Pollinations (no key), OpenAI
  * video:  Hugging Face (optional, experimental); the workspace primarily builds
            promo videos locally in video_maker.py

Design goals
------------
- Free first: paid providers (OpenAI / Anthropic) are skipped unless
  ALLOW_PAID=true or the caller explicitly picks one.
- Never crash because one provider is down: candidates are tried in order of
  fit and every failure is recorded and skipped.
- Keys live in .env. Managers can update them from the Connections page
  (update_env), which also updates os.environ so no restart is needed for keys;
  the Telegram bot token still needs a restart to reconnect.
"""

import base64
import io
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
load_dotenv(ENV_PATH)

_UA = {"User-Agent": "BliphuB-Hub/1.0"}
_CLOUD = object()  # sendinel: run this job on Cloudflare, not in a thread pool


class ProviderError(RuntimeError):
    """A single provider failed (network, auth, quota, bad response...)."""


class RouterError(RuntimeError):
    """Every candidate provider failed."""


# --------------------------------------------------------------------- env
def env(name, default=""):
    value = os.getenv(name)
    return default if value is None else value.strip()


def allow_paid():
    return env("ALLOW_PAID", "false").lower() in ("1", "true", "yes", "on")


_ENV_LOCK = threading.Lock()
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def update_env(updates):
    """Persist KEY=VALUE pairs to .env (replacing existing lines, dropping duplicates).

    Empty string removes the key. os.environ is updated immediately.
    """
    for key in updates:
        if not _KEY_RE.match(key):
            raise ValueError(f"Invalid setting name: {key}")
    with _ENV_LOCK:
        lines = []
        if os.path.isfile(ENV_PATH):
            with open(ENV_PATH, "r", encoding="utf-8", errors="ignore") as fh:
                lines = fh.read().splitlines()
        pending = dict(updates)
        out = []
        for line in lines:
            m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
            if m and m.group(1) in updates:
                key = m.group(1)
                if key not in pending:  # duplicate line for a key we already wrote
                    continue
                value = pending.pop(key)
                value = "" if value is None else str(value)
                value = value.replace("\r", "").replace("\n", " ").strip()
                if value:
                    out.append(f"{key}={value}")
            else:
                out.append(line)
        for key, value in pending.items():
            value = "" if value is None else str(value).strip()
            if value:
                out.append(f"{key}={value}")
        tmp = ENV_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
        os.replace(tmp, ENV_PATH)
        for key, value in updates.items():
            value = "" if value is None else str(value).strip()
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)


def mask_secret(value):
    value = (value or "").strip()
    if not value:
        return ""
    return "••••" + value[-4:] if len(value) > 8 else "••••"


# --------------------------------------------------------------- registry
TEXT_PROVIDERS = [
    {
        "id": "gemini", "label": "Google Gemini", "free": True, "vision": True,
        "key_env": ["GEMINI_API_KEY"], "model_env": "GEMINI_TEXT_MODEL",
        "model": "gemini-2.5-flash", "signup": "https://aistudio.google.com/apikey",
        "note": "Free tier with daily limits. Also reads images.",
        "scores": {"strategy": 8.8, "analysis": 9.0, "creative": 8.6, "code": 8.6,
                   "design_brief": 9.4, "general": 9.0},
    },
    {
        "id": "groq", "label": "Groq (Llama)", "free": True, "vision": False,
        "key_env": ["GROQ_API_KEY"], "model_env": "GROQ_MODEL",
        "model": "llama-3.3-70b-versatile", "signup": "https://console.groq.com/keys",
        "note": "Very fast and free within rate limits.",
        "scores": {"strategy": 8.1, "analysis": 8.0, "creative": 8.0, "code": 8.0,
                   "design_brief": 7.2, "general": 8.4},
    },
    {
        "id": "openrouter", "label": "OpenRouter", "free": True, "vision": False,
        "key_env": ["OPENROUTER_API_KEY"], "model_env": "OPENROUTER_MODEL",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "signup": "https://openrouter.ai/keys",
        "note": "Use a model id ending in ':free' to stay free.",
        "scores": {"strategy": 8.2, "analysis": 8.0, "creative": 8.0, "code": 8.0,
                   "design_brief": 7.6, "general": 8.2},
    },
    {
        "id": "mistral", "label": "Mistral AI", "free": True, "vision": False,
        "key_env": ["MISTRAL_API_KEY"], "model_env": "MISTRAL_MODEL",
        "model": "mistral-small-latest", "signup": "https://console.mistral.ai/api-keys",
        "note": "Free experiment tier.",
        "scores": {"strategy": 8.0, "analysis": 7.6, "creative": 8.0, "code": 7.6,
                   "design_brief": 7.4, "general": 8.0},
    },
    {
        "id": "cerebras", "label": "Cerebras", "free": True, "vision": False,
        "key_env": ["CEREBRAS_API_KEY"], "model_env": "CEREBRAS_MODEL",
        "model": "llama-3.3-70b", "signup": "https://cloud.cerebras.ai/",
        "note": "Free developer tier, extremely fast.",
        "scores": {"strategy": 7.6, "analysis": 7.6, "creative": 7.6, "code": 8.0,
                   "design_brief": 7.0, "general": 7.6},
    },
    {
        "id": "github", "label": "GitHub Models", "free": True, "vision": False,
        "key_env": ["GITHUB_TOKEN"], "model_env": "GITHUB_MODEL",
        "model": "openai/gpt-4o-mini", "signup": "https://github.com/settings/tokens",
        "note": "Free with any GitHub account (fine-grained token with 'models: read').",
        "scores": {"strategy": 7.6, "analysis": 7.6, "creative": 7.6, "code": 7.8,
                   "design_brief": 7.4, "general": 7.6},
    },
    {
        "id": "cloudflare", "label": "Cloudflare Workers AI", "free": True, "vision": False,
        "key_env": ["CF_ACCOUNT_ID", "CF_API_TOKEN"], "model_env": "CF_TEXT_MODEL",
        "model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "signup": "https://dash.cloudflare.com/profile/api-tokens",
        "note": "Uses the same Cloudflare account as the image generator. Daily free allowance.",
        "scores": {"strategy": 7.8, "analysis": 7.6, "creative": 7.8, "code": 7.6,
                   "design_brief": 7.2, "general": 7.8},
    },
    {
        "id": "ollama", "label": "Ollama (this PC)", "free": True, "vision": True,
        "key_env": [], "model_env": "LLM_MODEL", "model": "llama3.2",
        "signup": "https://ollama.com/download",
        "note": "Runs offline on your 32 GB RAM. Slower on a 4 GB GPU, used as fallback.",
        "scores": {"strategy": 5.0, "analysis": 5.0, "creative": 5.0, "code": 5.0,
                   "design_brief": 5.0, "general": 6.0},
    },
    {
        "id": "openai", "label": "OpenAI GPT", "free": False, "vision": True,
        "key_env": ["OPENAI_API_KEY"], "model_env": "OPENAI_TEXT_MODEL",
        "model": "gpt-4o-mini", "signup": "https://platform.openai.com/api-keys",
        "note": "Paid API key. Only used when 'Allow paid providers' is on or picked explicitly.",
        "scores": {"strategy": 9.2, "analysis": 9.0, "creative": 9.2, "code": 9.4,
                   "design_brief": 9.2, "general": 9.0},
    },
    {
        "id": "anthropic", "label": "Anthropic Claude", "free": False, "vision": True,
        "key_env": ["ANTHROPIC_API_KEY"], "model_env": "ANTHROPIC_MODEL",
        "model": "claude-sonnet-4-5", "signup": "https://console.anthropic.com/settings/keys",
        "note": "Paid API key. Strong on strategy and long-form writing.",
        "scores": {"strategy": 9.5, "analysis": 9.0, "creative": 9.5, "code": 9.6,
                   "design_brief": 8.8, "general": 9.0},
    },
]

IMAGE_PROVIDERS = [
    {
        "id": "gemini", "label": "Google Gemini Image", "free": True, "refs": True,
        "key_env": ["GEMINI_API_KEY"], "model_env": "GEMINI_IMAGE_MODEL",
        "model": "gemini-2.5-flash-image", "signup": "https://aistudio.google.com/apikey",
        "note": "Free tier (limited per day). Can edit/keep your reference images.",
        "scores": {"design": 9.4, "ad_creative": 9.3, "logo": 8.8, "edit": 9.5},
    },
    {
        "id": "cloudflare", "label": "Cloudflare FLUX.2", "free": True, "refs": True,
        "key_env": ["CF_ACCOUNT_ID", "CF_API_TOKEN"], "model_env": "CF_IMAGE_MODEL",
        "model": "@cf/black-forest-labs/flux-2-klein-4b",
        "signup": "https://dash.cloudflare.com/profile/api-tokens",
        "note": "Already connected. Daily free allowance, edits reference images.",
        "scores": {"design": 8.2, "ad_creative": 8.0, "logo": 7.8, "edit": 8.2},
    },
    {
        "id": "hf", "label": "Hugging Face (FLUX)", "free": True, "refs": False,
        "key_env": ["HF_TOKEN"], "model_env": "HF_IMAGE_MODEL",
        "model": "black-forest-labs/FLUX.1-schnell", "signup": "https://huggingface.co/settings/tokens",
        "note": "Free monthly inference credits.",
        "scores": {"design": 8.0, "ad_creative": 7.8, "logo": 7.5, "edit": 5.0},
    },
    {
        "id": "pollinations", "label": "Pollinations (no key)", "free": True, "refs": False,
        "key_env": [], "model_env": "", "model": "flux", "signup": "https://pollinations.ai",
        "note": "Works with zero setup. Can be busy; used as a last-resort free fallback.",
        "scores": {"design": 6.4, "ad_creative": 6.4, "logo": 6.2, "edit": 4.0},
    },
    {
        "id": "openai", "label": "OpenAI Image", "free": False, "refs": True,
        "key_env": ["OPENAI_API_KEY"], "model_env": "OPENAI_IMAGE_MODEL",
        "model": "gpt-image-1", "signup": "https://platform.openai.com/api-keys",
        "note": "Paid. Only used when 'Allow paid providers' is on or picked explicitly.",
        "scores": {"design": 9.7, "ad_creative": 9.6, "logo": 9.2, "edit": 9.7},
    },
]

VIDEO_PROVIDERS = [
    {
        "id": "local", "label": "BliphuB Video Studio (this PC)", "free": True, "refs": True,
        "key_env": [], "model_env": "", "model": "AI images + voiceover + motion",
        "signup": "", "note": "Always available. Turns AI-generated images into a real MP4 ad "
                              "with captions and free AI voiceover. Runs on CPU (no GPU needed).",
        "scores": {"ad_video": 8.0},
    },
    {
        "id": "hf", "label": "Hugging Face AI video (experimental)", "free": True, "refs": False,
        "key_env": ["HF_TOKEN", "HF_VIDEO_MODEL"], "model_env": "HF_VIDEO_MODEL",
        "model": "", "signup": "https://huggingface.co/settings/tokens",
        "note": "Optional real text-to-video. Set HF_VIDEO_MODEL to a video model id on "
                "Hugging Face Inference Providers. Availability varies.",
        "scores": {"ad_video": 9.0},
    },
]

TEXT_TASKS = ("strategy", "analysis", "creative", "code", "design_brief", "general")
IMAGE_TASKS = ("design", "ad_creative", "logo", "edit")

_BY_ID = {p["id"]: p for p in TEXT_PROVIDERS}


# ------------------------------------------------------- provider status
def _missing_keys(spec):
    return [k for k in spec["key_env"] if not env(k)]


def _ollama_up():
    try:
        r = requests.get(f"{env('OLLAMA_BASE_URL', 'http://127.0.0.1:11434')}/api/tags", timeout=1.5)
        return r.status_code == 200
    except requests.RequestException:
        return False


def _spec_model(spec):
    return env(spec["model_env"], spec["model"]) if spec.get("model_env") else spec.get("model", "")


def is_configured(spec, check_local=False):
    if _missing_keys(spec):
        return False
    if spec["id"] == "ollama" and check_local:
        return _ollama_up()
    return True


def provider_status(check_local=True):
    """Everything the Connections page needs (never includes raw secrets)."""
    def row(spec, kind):
        missing = _missing_keys(spec)
        configured = not missing
        if spec["id"] == "ollama" and check_local:
            configured = _ollama_up()
        if kind == "video" and spec["id"] == "local":
            import video_maker  # local import avoids circulars
            configured = True
            note_extra = f"ffmpeg: {'found' if video_maker.find_ffmpeg() else 'not found'} · " \
                         f"voiceover: {'on' if video_maker.tts_available() else 'off'}"
        else:
            note_extra = ""
        return {
            "id": spec["id"], "label": spec["label"], "kind": kind,
            "free": spec.get("free", True), "vision": spec.get("vision", False),
            "configured": configured, "keys_set": [k for k in spec["key_env"] if env(k)],
            "missing": missing, "model": _spec_model(spec), "model_env": spec.get("model_env", ""),
            "key_env": spec["key_env"], "signup": spec.get("signup", ""),
            "note": " ".join(x for x in [spec.get("note", ""), note_extra] if x),
        }
    return {
        "text": [row(s, "text") for s in TEXT_PROVIDERS],
        "image": [row(s, "image") for s in IMAGE_PROVIDERS],
        "video": [row(s, "video") for s in VIDEO_PROVIDERS],
        "allow_paid": allow_paid(),
        "ollama_up": _ollama_up(),
        "council_max": max(2, min(5, int(env("AI_COUNCIL_MAX", "3") or 3))),
    }


# --------------------------------------------------------------- ranking
def _rank(specs, task, need_vision=False, include_paid=None, explicit=None, check_local=True):
    if include_paid is None:
        include_paid = allow_paid()
    if explicit:
        spec = _BY_ID.get(explicit)
        if spec is None:
            raise RouterError(f"Unknown model '{explicit}'.")
        if not is_configured(spec, check_local=check_local):
            raise RouterError(f"{spec['label']} is not configured. Add its key in Connections.")
        if not spec["free"] and not include_paid and explicit != spec["id"]:
            raise RouterError(f"{spec['label']} is a paid provider.")
        return [spec]
    ranked = []
    for spec in specs:
        if not spec.get("free", True) and not include_paid:
            continue
        if need_vision and not spec.get("vision"):
            # still keep non-vision as a later fallback (they get a text note)
            pass
        configured = not _missing_keys(spec)
        if not configured:
            continue
        score = spec.get("scores", {}).get(task, 7.0)
        if need_vision and spec.get("vision"):
            score += 20
        if spec["id"] == "ollama":
            score -= 2  # prefer cloud free tiers; local is the safety net
        ranked.append((score, 0 if spec.get("free", True) else 1, spec))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    return [s for _, _, s in ranked]


def ranked_text(task="general", need_vision=False, include_paid=None, explicit=None):
    return [s["id"] for s in _rank(TEXT_PROVIDERS, task, need_vision, include_paid, explicit)]


def _rank_image(task="design", has_refs=False, include_paid=None, explicit=None):
    if include_paid is None:
        include_paid = allow_paid()
    by_id = {p["id"]: p for p in IMAGE_PROVIDERS}
    if explicit:
        spec = by_id.get(explicit)
        if spec is None:
            raise RouterError(f"Unknown image model '{explicit}'.")
        if _missing_keys(spec):
            raise RouterError(f"{spec['label']} is not configured. Add its key in Connections.")
        return [spec]
    ranked = []
    for spec in IMAGE_PROVIDERS:
        if not spec.get("free", True) and not include_paid:
            continue
        if _missing_keys(spec):
            continue
        score = spec.get("scores", {}).get(task, 7.0)
        if has_refs and not spec.get("refs"):
            score -= 3.5
        ranked.append((score, 0 if spec.get("free", True) else 1, spec))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    return [s for _, _, s in ranked]


# ---------------------------------------------------------- HTTP helpers
def _short(text, n=260):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:n]


def _raise_http(provider, response):
    detail = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = err.get("message") or json.dumps(err)[:200]
            elif err:
                detail = str(err)
            else:
                detail = data.get("message") or data.get("detail") or ""
    except Exception:
        detail = response.text or ""
    raise ProviderError(f"{provider} HTTP {response.status_code}: {_short(detail) or 'request failed'}")


def _as_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict):
                out.append(str(part.get("text") or part.get("content") or ""))
            else:
                out.append(str(part))
        return "".join(out)
    return "" if content is None else str(content)


def _plain_messages(messages, with_images=False):
    """OpenAI-style messages: role, content(str), optional images(list b64)."""
    out = []
    for m in messages:
        role = m.get("role", "user")
        if role not in ("system", "user", "assistant"):
            role = "user"
        text = _as_text(m.get("content", ""))
        images = m.get("images") or []
        if images and role == "user":
            if with_images:
                parts = [{"type": "text", "text": text or "Describe the attached image."}]
                for img in images[:4]:
                    parts.append({"type": "image_url",
                                  "image_url": {"url": f"data:image/png;base64,{img}"}})
                out.append({"role": role, "content": parts})
                continue
            text = (text + "\n[The user attached an image; you cannot see it directly. "
                           "Answer from the text and say what extra detail you would need.]").strip()
        out.append({"role": role, "content": text})
    return out


# ------------------------------------------------------ text provider calls
def _call_openai_compatible(base, key, model, messages, max_tokens, temperature, timeout,
                            provider_label, extra_headers=None, vision=False):
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", **_UA}
    headers.update(extra_headers or {})
    payload = {
        "model": model,
        "messages": _plain_messages(messages, with_images=vision),
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    try:
        r = requests.post(f"{base.rstrip('/')}/chat/completions", headers=headers,
                          json=payload, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"{provider_label}: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http(provider_label, r)
    try:
        data = r.json()
        return _as_text(data["choices"][0]["message"]["content"]).strip()
    except Exception:
        raise ProviderError(f"{provider_label}: unexpected response format")


def _call_anthropic(key, model, messages, max_tokens, temperature, timeout):
    label = "Anthropic Claude"
    system = "\n\n".join(_as_text(m.get("content", "")) for m in messages if m.get("role") == "system")
    conv = []
    for m in messages:
        if m.get("role") == "system":
            continue
        role = "assistant" if m.get("role") == "assistant" else "user"
        text = _as_text(m.get("content", ""))
        images = m.get("images") or []
        if images and role == "user":
            content = [{"type": "image",
                        "source": {"type": "base64", "media_type": "image/png", "data": img}}
                       for img in images[:4]]
            content.append({"type": "text", "text": text or "Describe the attached image."})
            conv.append({"role": role, "content": content})
        else:
            conv.append({"role": role, "content": text or "(empty)"})
    body = {"model": model, "max_tokens": max_tokens, "temperature": temperature, "messages": conv}
    if system:
        body["system"] = system
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json", **_UA}
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=body, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"{label}: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http(label, r)
    try:
        parts = r.json().get("content", [])
        return "".join(p.get("text", "") for p in parts if p.get("type") == "text").strip()
    except Exception:
        raise ProviderError(f"{label}: unexpected response format")


def _gemini_contents(messages):
    system_parts, contents = [], []
    for m in messages:
        role = m.get("role", "user")
        text = _as_text(m.get("content", ""))
        if role == "system":
            system_parts.append({"text": text})
            continue
        g_role = "model" if role == "assistant" else "user"
        parts = []
        if text:
            parts.append({"text": text})
        for img in (m.get("images") or [])[:4]:
            if role == "user":
                parts.append({"inline_data": {"mime_type": "image/png", "data": img}})
        if not parts:
            parts.append({"text": "(empty)"})
        contents.append({"role": g_role, "parts": parts})
    if not contents:
        contents.append({"role": "user", "parts": [{"text": "Hello"}]})
    return system_parts, contents


def _gemini_generate(model, key, body, timeout, label):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"x-goog-api-key": key, "Content-Type": "application/json", **_UA}
    try:
        r = requests.post(url, headers=headers, json=body, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"{label}: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http(label, r)
    try:
        return r.json()
    except Exception:
        raise ProviderError(f"{label}: unexpected response format")


def _call_gemini(key, model, messages, max_tokens, temperature, timeout):
    label = "Google Gemini"
    system_parts, contents = _gemini_contents(messages)
    body = {"contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system_parts:
        body["systemInstruction"] = {"parts": system_parts}
    data = _gemini_generate(model, key, body, timeout, label)
    candidates = data.get("candidates") or []
    if not candidates:
        feedback = data.get("promptFeedback", {}).get("blockReason", "no candidates")
        raise ProviderError(f"{label}: blocked or empty response ({feedback})")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    if not text:
        raise ProviderError(f"{label}: empty response")
    return text


def _call_cloudflare(account, token, model, messages, max_tokens, temperature, timeout):
    label = "Cloudflare Workers AI"
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
    body = {"messages": _plain_messages(messages, with_images=False),
            "max_tokens": max_tokens, "temperature": temperature}
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {token}", **_UA}, json=body, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"{label}: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http(label, r)
    try:
        data = r.json()
        result = data.get("result", data)
        if isinstance(result, dict):
            text = _as_text(result.get("response") or result.get("choices") or "")
        else:
            text = _as_text(result)
        if not text.strip():
            raise ProviderError(f"{label}: empty response")
        return text.strip()
    except ProviderError:
        raise
    except Exception:
        raise ProviderError(f"{label}: unexpected response format")


def _call_ollama(messages, model, timeout):
    label = "Ollama (local)"
    base = env("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    msgs = []
    for m in messages:
        role = m.get("role", "user")
        item = {"role": role if role in ("system", "user", "assistant") else "user",
                "content": _as_text(m.get("content", ""))}
        if m.get("images") and role == "user":
            item["images"] = m["images"][:4]
        msgs.append(item)
    try:
        r = requests.post(f"{base.rstrip('/')}/api/chat",
                          json={"model": model, "messages": msgs, "stream": False,
                                "options": {"temperature": 0.4}},
                          timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"{label}: offline or unreachable ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http(label, r)
    try:
        return _as_text(r.json()["message"]["content"]).strip()
    except Exception:
        raise ProviderError(f"{label}: unexpected response format")


def call_provider(provider_id, messages, max_tokens=1400, temperature=0.6, timeout=90, model=None):
    """Call one text provider. Raises ProviderError on any failure."""
    spec = _BY_ID.get(provider_id)
    if not spec:
        raise ProviderError(f"Unknown provider '{provider_id}'.")
    model = model or _spec_model(spec)
    missing = _missing_keys(spec)
    if missing:
        raise ProviderError(f"{spec['label']} is missing: {', '.join(missing)}")

    if provider_id == "gemini":
        return _call_gemini(env("GEMINI_API_KEY"), model, messages, max_tokens, temperature, timeout)
    if provider_id == "groq":
        return _call_openai_compatible("https://api.groq.com/openai/v1", env("GROQ_API_KEY"), model,
                                       messages, max_tokens, temperature, timeout, spec["label"])
    if provider_id == "openrouter":
        return _call_openai_compatible("https://openrouter.ai/api/v1", env("OPENROUTER_API_KEY"), model,
                                       messages, max_tokens, temperature, timeout, spec["label"],
                                       extra_headers={"HTTP-Referer": "http://localhost",
                                                      "X-Title": "BliphuB Hub"})
    if provider_id == "mistral":
        return _call_openai_compatible("https://api.mistral.ai/v1", env("MISTRAL_API_KEY"), model,
                                       messages, max_tokens, temperature, timeout, spec["label"])
    if provider_id == "cerebras":
        return _call_openai_compatible("https://api.cerebras.ai/v1", env("CEREBRAS_API_KEY"), model,
                                       messages, max_tokens, temperature, timeout, spec["label"])
    if provider_id == "github":
        return _call_openai_compatible("https://models.github.ai/inference", env("GITHUB_TOKEN"), model,
                                       messages, max_tokens, temperature, timeout, spec["label"],
                                       extra_headers={"Accept": "application/vnd.github+json"})
    if provider_id == "openai":
        return _call_openai_compatible("https://api.openai.com/v1", env("OPENAI_API_KEY"), model,
                                       messages, max_tokens, temperature, timeout, spec["label"],
                                       vision=True)
    if provider_id == "anthropic":
        return _call_anthropic(env("ANTHROPIC_API_KEY"), model, messages, max_tokens, temperature, timeout)
    if provider_id == "cloudflare":
        return _call_cloudflare(env("CF_ACCOUNT_ID"), env("CF_API_TOKEN"), model, messages,
                                max_tokens, temperature, timeout)
    if provider_id == "ollama":
        return _call_ollama(messages, model, timeout=max(timeout, 180))
    raise ProviderError(f"Provider '{provider_id}' is not implemented.")


def _public(spec):
    return {"provider": spec["id"], "provider_label": spec["label"], "model": _spec_model(spec),
            "free": bool(spec.get("free", True))}


def chat(messages, task="general", need_vision=False, explicit=None, max_tokens=1400,
         temperature=0.6, timeout=90, chain=None):
    """Try the best available providers for `task` until one answers.

    Returns: {text, provider, provider_label, model, free, task, attempts}
    """
    attempts = []
    if chain is None:
        candidates = _rank(TEXT_PROVIDERS, task, need_vision=need_vision,
                           explicit=explicit, check_local=False)
    else:
        candidates = [c for c in chain if c in _BY_ID]
    if not candidates:
        raise RouterError(
            "No AI model is available. Open Connections and add a free key "
            "(Gemini, Groq, OpenRouter...) or start Ollama on this PC."
        )
    for spec in candidates:
        try:
            text = call_provider(spec["id"], messages, max_tokens=max_tokens,
                                 temperature=temperature, timeout=timeout)
            if not text:
                raise ProviderError("empty response")
            return {"text": text, "task": task, "attempts": attempts, **_public(spec)}
        except ProviderError as e:
            attempts.append({"provider": spec["id"], "provider_label": spec["label"], "error": str(e)[:300]})
        except Exception as e:  # never let a provider bug break routing
            attempts.append({"provider": spec["id"], "provider_label": spec["label"],
                             "error": f"{e.__class__.__name__}: {str(e)[:200]}"})
    summary = "; ".join(f"{a['provider_label']}: {a['error']}" for a in attempts[:4])
    raise RouterError(f"All AI providers failed. {summary}")


def council(messages, task="strategy", max_models=None, max_tokens=1500, timeout=100):
    """Ask several different models the same question, then synthesise the best answer."""
    limit = max_models or max(2, min(5, int(env("AI_COUNCIL_MAX", "3") or 3)))
    candidates = _rank(TEXT_PROVIDERS, task, need_vision=False, check_local=False)[:limit]
    if len(candidates) < 2:
        # Not enough providers for a real council: answer with the best single one.
        result = chat(messages, task=task, max_tokens=max_tokens, timeout=timeout)
        result["opinions"] = []
        result["council_note"] = "Only one AI model is connected, so a single expert answered."
        return result

    opinions, attempts = [], []

    def run(spec):
        return spec, call_provider(spec["id"], messages, max_tokens=max_tokens,
                                   temperature=0.65, timeout=timeout)

    for spec in candidates:
        # run sequentially: free tiers often rate-limit parallel bursts from one IP
        try:
            _, text = run(spec)
            if text.strip():
                opinions.append({**_public(spec), "text": text.strip()})
            else:
                attempts.append({"provider": spec["id"], "error": "empty response"})
        except Exception as e:
            attempts.append({"provider": spec["id"], "provider_label": spec["label"],
                             "error": str(e)[:250]})

    if not opinions:
        raise RouterError("All models in the council failed: " +
                          "; ".join(f"{a.get('provider_label', a['provider'])}: {a['error']}" for a in attempts[:4]))

    if len(opinions) == 1:
        only = opinions[0]
        return {**{k: only[k] for k in ("text", "provider", "provider_label", "model", "free")},
                "task": task, "opinions": opinions, "attempts": attempts,
                "council_note": "Only one model answered this time."}

    # Synthesise with the highest-ranked model that answered (prefer one that took part).
    synth_spec = next((s for s in candidates if s["id"] == opinions[0]["provider"]), candidates[0])
    blocks = []
    for i, op in enumerate(opinions, 1):
        blocks.append(f"--- Expert {i} ({op['provider_label']} · {op['model']}) ---\n{op['text'][:6000]}")
    user_question = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user_question = _as_text(m.get("content", ""))[:3000]
            break
    synth_messages = [
        {"role": "system", "content":
            "You are the chief editor of BliphuB's AI Council. Several expert AI models answered "
            "the same request from a colleague. Combine their answers into ONE superior final answer "
            "in the user's language (Arabic or English). Keep every strong idea, resolve conflicts "
            "with your own judgement, remove repetition and nonsense, and keep the structure clean "
            "(short paragraphs, bullets, **bold** lead-ins). Do not mention 'Expert 1/2' or the "
            "council process in the final answer; simply give the best possible response."},
        {"role": "user", "content": f"Original request:\n{user_question}\n\n" + "\n\n".join(blocks)},
    ]
    try:
        synth = call_provider(synth_spec["id"], synth_messages, max_tokens=max_tokens,
                              temperature=0.4, timeout=timeout)
        final = {"text": synth, **_public(synth_spec)}
    except Exception as e:
        attempts.append({"provider": synth_spec["id"], "error": f"synthesis failed: {e}"[:250]})
        best = opinions[0]
        final = {"text": best["text"], **{k: best[k] for k in ("provider", "provider_label", "model", "free")}}
    return {**final, "task": task, "opinions": opinions, "attempts": attempts, "council": True}


# ------------------------------------------------------ image generation
_BYTES_RE = re.compile(rb"\x89PNG\r\n\x1a\n|\xff\xd8\xff")


def _ratio(width, height):
    options = {"1:1": 1.0, "16:9": 16 / 9, "9:16": 9 / 16, "4:3": 4 / 3, "3:4": 3 / 4,
               "3:2": 1.5, "2:3": 2 / 3, "4:5": 0.8, "5:4": 1.25, "21:9": 21 / 9}
    target = max(0.1, width / max(1, height))
    return min(options.items(), key=lambda kv: abs(kv[1] - target) / kv[1])[0]


def _img_gemini(prompt, width, height, refs, timeout=180):
    key = env("GEMINI_API_KEY")
    model = env("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
    parts = [{"text": prompt.strip()}]
    for path in (refs or [])[:3]:
        mime, data = _read_image(path)
        parts.append({"inline_data": {"mime_type": mime, "data": data}})
    base_body = {"contents": [{"role": "user", "parts": parts}]}
    cfg = {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": _ratio(width, height)}}
    try:
        data = _gemini_generate(model, key, {**base_body, "generationConfig": cfg}, timeout,
                                "Google Gemini Image")
    except ProviderError as e:
        if "400" in str(e) or "imageConfig" in str(e):
            data = _gemini_generate(model, key, {**base_body, "generationConfig": {"responseModalities": ["IMAGE"]}},
                                    timeout, "Google Gemini Image")
        else:
            raise
    for cand in data.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"]), _ext_for_mime(inline.get("mimeType") or inline.get("mime_type"))
    raise ProviderError("Google Gemini Image: the model did not return an image (prompt may have been blocked)")


def _read_image(path):
    from PIL import Image
    mime = "image/png"
    try:
        with Image.open(path) as im:
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            buf = io.BytesIO()
            if im.mode == "RGBA" or im.format == "PNG":
                im.save(buf, "PNG")
            else:
                im.save(buf, "JPEG", quality=92)
                mime = "image/jpeg"
            return mime, base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        raise ProviderError(f"Could not read reference image: {e}")


def _ext_for_mime(mime):
    mime = (mime or "").lower()
    if "jpeg" in mime or "jpg" in mime:
        return ".jpg"
    if "webp" in mime:
        return ".webp"
    return ".png"


def _img_cloudflare(prompt, width, height, refs, timeout=180):
    from PIL import Image
    account, token = env("CF_ACCOUNT_ID"), env("CF_API_TOKEN")
    model = env("CF_IMAGE_MODEL", "@cf/black-forest-labs/flux-2-klein-4b")
    files = {"prompt": (None, prompt.strip()), "width": (None, str(int(width))),
             "height": (None, str(int(height)))}
    w, h = int(width), int(height)
    for i, path in enumerate((refs or [])[:4]):
        try:
            with Image.open(path) as im:
                im = im.convert("RGB")
                scale = min(1.0, 512 / max(im.size))
                im = im.resize((max(64, int(im.width * scale) // 8 * 8),
                                max(64, int(im.height * scale) // 8 * 8)))
                buf = io.BytesIO()
                im.save(buf, "PNG")
                if i == 0:
                    w, h = im.size
                files[f"input_image_{i}"] = (f"input{i}.png", buf.getvalue(), "image/png")
        except Exception as e:
            raise ProviderError(f"Cloudflare FLUX: bad reference image ({e})")
    if refs:
        files["width"] = (None, str(w))
        files["height"] = (None, str(h))
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {token}", **_UA}, files=files, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"Cloudflare FLUX: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http("Cloudflare FLUX", r)
    ctype = r.headers.get("content-type", "")
    if ctype.startswith("image/"):
        return r.content, _ext_for_mime(ctype)
    try:
        data = r.json()
        return base64.b64decode(data["result"]["image"]), ".png"
    except Exception:
        raise ProviderError(f"Cloudflare FLUX: unexpected response ({_short(r.text)})")


def _img_hf(prompt, width, height, refs, timeout=180):
    token = env("HF_TOKEN")
    model = env("HF_IMAGE_MODEL", "black-forest-labs/FLUX.1-schnell")
    url = env("HF_IMAGE_URL", f"https://router.huggingface.co/hf-inference/models/{model}")
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {token}", "Accept": "image/png", **_UA},
                          json={"inputs": prompt.strip(),
                                "parameters": {"width": int(width), "height": int(height)}},
                          timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"Hugging Face image: network error ({e.__class__.__name__})")
    if r.status_code == 503:
        raise ProviderError("Hugging Face image: model is loading, try again shortly")
    if r.status_code != 200:
        _raise_http("Hugging Face image", r)
    ctype = r.headers.get("content-type", "")
    if ctype.startswith("image/"):
        return r.content, _ext_for_mime(ctype)
    raise ProviderError(f"Hugging Face image: unexpected response ({_short(r.text)})")


def _img_pollinations(prompt, width, height, refs, timeout=170):
    from urllib.parse import quote
    seed = int(time.time()) % 1000000
    enhanced = prompt.strip()
    if refs:
        enhanced += " (use the described reference style)"
    url = f"https://image.pollinations.ai/prompt/{quote(enhanced[:1500], safe='')}"
    params = {"width": int(width), "height": int(height), "seed": seed, "nologo": "true",
              "model": env("POLLINATIONS_MODEL", "flux")}
    token = env("POLLINATIONS_TOKEN")
    headers = dict(_UA)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = requests.get(url, params=params, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"Pollinations: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http("Pollinations", r)
    if not r.headers.get("content-type", "").startswith("image/"):
        raise ProviderError("Pollinations: response was not an image")
    return r.content, _ext_for_mime(r.headers.get("content-type"))


def _img_openai(prompt, width, height, refs, timeout=240):
    key = env("OPENAI_API_KEY")
    model = env("OPENAI_IMAGE_MODEL", "gpt-image-1")
    size = "1024x1024"
    target = width / max(1, height)
    if target > 1.15:
        size = "1536x1024"
    elif target < 0.87:
        size = "1024x1536"
    headers = {"Authorization": f"Bearer {key}", **_UA}
    try:
        if refs:
            files = []
            handles = []
            try:
                for path in refs[:4]:
                    from PIL import Image
                    with Image.open(path) as im:
                        im = im.convert("RGB")
                        buf = io.BytesIO()
                        im.save(buf, "PNG")
                    handles.append(io.BytesIO(buf.getvalue()))
                    files.append(("image[]", (f"ref{len(files)}.png", handles[-1], "image/png")))
                r = requests.post("https://api.openai.com/v1/images/edits", headers=headers,
                                  data={"model": model, "prompt": prompt.strip(), "size": size},
                                  files=files, timeout=timeout)
            finally:
                for hnd in handles:
                    hnd.close()
        else:
            r = requests.post("https://api.openai.com/v1/images/generations", headers=headers,
                              json={"model": model, "prompt": prompt.strip(), "size": size, "n": 1},
                              timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"OpenAI Image: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http("OpenAI Image", r)
    try:
        item = r.json()["data"][0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"]), ".png"
        if item.get("url"):
            img = requests.get(item["url"], timeout=90, headers=_UA)
            img.raise_for_status()
            return img.content, _ext_for_mime(img.headers.get("content-type"))
    except ProviderError:
        raise
    except Exception as e:
        raise ProviderError(f"OpenAI Image: unexpected response ({e})")
    raise ProviderError("OpenAI Image: no image returned")


_IMG_FUNCS = {"gemini": _img_gemini, "cloudflare": _img_cloudflare, "hf": _img_hf,
              "pollinations": _img_pollinations, "openai": _img_openai}


def generate_image(prompt, width=1024, height=1024, refs=None, task="design",
                   explicit=None, include_paid=None):
    """Create an image with the best available image provider (falling back on failure).

    Returns: {data(bytes), ext, provider, provider_label, model, free, prompt, attempts}
    """
    prompt = (prompt or "").strip()
    if len(prompt) < 3:
        raise RouterError("Write a short description of the image you want.")
    width = max(256, min(2048, int(width) // 8 * 8))
    height = max(256, min(2048, int(height) // 8 * 8))
    refs = [p for p in (refs or []) if p and os.path.isfile(p)]
    if refs:
        task = "edit" if task not in IMAGE_TASKS else task
    candidates = _rank_image(task, has_refs=bool(refs), include_paid=include_paid, explicit=explicit)
    if not candidates:
        raise RouterError("No image model is configured. Add a free Gemini key in Connections "
                          "(or Cloudflare keys), then try again.")
    # If references exist, prefer providers that actually accept them.
    if refs:
        candidates = sorted(candidates, key=lambda s: 0 if s.get("refs") else 1)
    attempts = []
    for spec in candidates:
        try:
            data, ext = _IMG_FUNCS[spec["id"]](prompt, width, height, refs if spec.get("refs") else None)
            if not data or len(data) < 500:
                raise ProviderError("empty or invalid image data")
            return {"data": data, "ext": ext, "prompt": prompt, "attempts": attempts,
                    "requested": {"width": width, "height": height}, **_public(spec)}
        except Exception as e:
            attempts.append({"provider": spec["id"], "provider_label": spec["label"],
                             "error": str(e)[:300]})
    raise RouterError("All image providers failed. " +
                      "; ".join(f"{a['provider_label']}: {a['error']}" for a in attempts[:3]))


# ------------------------------------------------------- optional AI video
def generate_ai_video(prompt, image_path=None, timeout=280):
    """Optional text/image-to-video through Hugging Face Inference Providers.

    Only attempted when both HF_TOKEN and HF_VIDEO_MODEL are set. Returns
    {data, ext, provider, provider_label, model, free}.
    """
    token, model = env("HF_TOKEN"), env("HF_VIDEO_MODEL")
    if not (token and model):
        raise ProviderError("AI video provider is not configured (set HF_TOKEN and HF_VIDEO_MODEL).")
    url = env("HF_VIDEO_URL", f"https://router.huggingface.co/hf-inference/models/{model}")
    payload = {"inputs": prompt.strip()}
    if image_path:
        mime, data = _read_image(image_path)
        payload["inputs"] = {"prompt": prompt.strip(),
                             "image": f"data:{mime};base64,{data}"}
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {token}", **_UA}, json=payload, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError(f"Hugging Face video: network error ({e.__class__.__name__})")
    if r.status_code != 200:
        _raise_http("Hugging Face video", r)
    ctype = r.headers.get("content-type", "")
    if ctype.startswith("video/") or ctype == "application/octet-stream":
        ext = ".webm" if "webm" in ctype else ".mp4"
        return {"data": r.content, "ext": ext, "provider": "hf", "provider_label": "Hugging Face AI video",
                "model": model, "free": True}
    if ctype.startswith("audio/"):
        return {"data": r.content, "ext": ".mp4", "provider": "hf", "provider_label": "Hugging Face AI video",
                "model": model, "free": True}
    raise ProviderError(f"Hugging Face video: unexpected response ({_short(r.text)})")


# ----------------------------------------------------- request classifier
_IMAGE_WORDS = r"(design|image|poster|banner|logo|thumbnail|visual|illustration|artwork|graphic|flyer|mockup|wallpaper|pic|picture|photo)"
_VIDEO_WORDS = r"(video|reel|reels|clip|animation|animate|tiktok|short\s+ad|motion\s+graphic|فيديو|ريلز|انيميشن)"
_CREATE_VERBS = r"(make|create|generate|design|draw|build|produce|render|craft|give\s+me|need|want|prepare|turn|صمم|اعمل|سوي|انشئ|اصنع|عايز|عاوز|محتاج)"
_AR_IMAGE = r"(تصميم|صورة|صوره|بوستر|بوست|لوجو|شعار|إعلان\s+مصور|اعلان\s+مصور|بانر|غلاف)"
_AR_CREATE = r"(صمم|اعمل\s+لي|اعمللي|سوي|سويلي|انشئ|اصنع|عايز|عاوز|محتاج)"


def classify_request(text, has_images=False):
    """Best-effort intent detection for Auto mode. Returns 'image'|'video'|'council'|'ads'|'text'."""
    t = (text or "").strip().lower()
    if not t:
        return "image" if has_images else "text"
    # explicit slash-like words typed without slash
    if re.search(rf"\b{_VIDEO_WORDS}\b", t) and (re.search(rf"\b{_CREATE_VERBS}\b", t) or has_images):
        if re.search(r"\b(make|create|generate|produce|render|animate|give\s+me|turn)\b|\b(فيديو|ريلز)\b", t) or has_images:
            return "video"
    if re.search(rf"\b{_IMAGE_WORDS}\b", t) and re.search(rf"\b{_CREATE_VERBS}\b", t):
        if re.search(r"\b(design|image|poster|banner|logo|thumbnail|visual|illustration|artwork|graphic|flyer|mockup|picture|photo)\b", t):
            # "design a strategy/plan" is not an image request
            if not re.search(r"\b(design\s+(a|the|my|our)?\s*(strategy|plan|system|process|framework|team|org)|system\s+design|graphic\s+design\s+strategy)\b", t):
                return "image"
    if re.search(rf"{_AR_IMAGE}", t) and re.search(rf"{_AR_CREATE}", t):
        return "image"
    if re.search(r"(compare\s+(all|every|the)\s+models|best\s+of\s+all|ask\s+(all|every)\s+models|ai\s+council|مجلس\s+الذكاء|قارن\s+كل\s+الموديلات)", t):
        return "council"
    if re.search(r"\b(meta\s+ads?|facebook\s+ads?|ads?\s+manager|ad\s+account|my\s+campaigns?|campaign\s+performance|campaign\s+insights|ad\s+spend|ad\s+performance|ads?\s+performance|cost\s+per\s+(result|click|lead|purchase)|roas|ctr|cpc|cpm)\b|(حملاتي|حملات\s+ميتا|إعلانات\s+ميتا|اعلانات\s+ميتا)", t):
        return "ads"
    return "text"


def route_task(text):
    """Pick the text task family: strategy|analysis|creative|code|design_brief|general."""
    t = (text or "").lower()
    if re.search(r"\b(code|coding|python|javascript|typescript|html|css|sql|regex|bug|debug|function|script|api\s+call|programming|algorithm|refactor)\b|(كود|برمجة|خطأ\s+في)", t):
        return "code"
    if re.search(r"\b(analy[sz]e|analysis|insights?|data|metrics?|statistics|report|numbers|roas|ctr|cpc|cpm|conversion\s+rate|forecast|budget\s+breakdown|compare|audit|تحليل|احصائيات|أرقام|ارقام)\b", t):
        return "analysis"
    if re.search(r"\b(strategy|strategic|marketing\s+plan|business\s+plan|campaign\s+plan|funnel|brand\s+positioning|target\s+audience|competitor|competition|launch\s+plan|growth\s+plan|go[\s-]to[\s-]market|pricing|roadmap|swot|استراتيجية|خطة\s+تسويق|خطة\s+عمل|دراسة\s+السوق)\b", t):
        return "strategy"
    if re.search(r"\b(write|copy|copywriting|caption|captions|slogan|headline|email|script|story|brainstorm|ideas?|names?|tagline|post|translate|rewrite|summari[sz]e|اكتب|صياغة|ترجمة|لخص)\b", t):
        return "creative"
    if re.search(r"\b(design\s+brief|creative\s+brief|design\s+concept|moodboard|mood\s+board)\b", t):
        return "design_brief"
    return "general"
