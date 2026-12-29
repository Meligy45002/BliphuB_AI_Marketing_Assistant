"""
BliphuB AI generation (Cloudflare Workers AI only)
--------------------------------------------------
- Text to image and instruction-based image editing: FLUX.2 klein
Video is not supported. Keys are read from .env (CF_ACCOUNT_ID, CF_API_TOKEN).
"""

import base64
import io
import os
import random
import threading

import requests

import rag_core  # loads .env
import store

CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID", "").strip()
CF_API_TOKEN = os.getenv("CF_API_TOKEN", "").strip()
# FLUX.2 klein does both text-to-image and instruction editing ("change the background to blue").
# For better quality try CF_IMAGE_MODEL=@cf/black-forest-labs/flux-2-klein-9b or flux-2-dev (slower, costs more).
CF_IMAGE_MODEL = os.getenv("CF_IMAGE_MODEL", "@cf/black-forest-labs/flux-2-klein-4b")
MAX_SIDE = min(512, int(os.getenv("GEN_MAX_SIDE", "512")))  # Cloudflare accepts input images up to 512px
SUPPORTED = {"image": "img2img", "txt2img": "txt2img"}
DEFAULT_NEGATIVE = (
    "blurry, low quality, distorted, deformed, text artifacts, watermark, "
    "oversaturated, cropped, jpeg artifacts"
)


class GenerationError(RuntimeError):
    pass


def configured():
    return bool(CF_ACCOUNT_ID and CF_API_TOKEN)


def status():
    return {
        "provider": "cloudflare",
        "online": configured(),
        "workflows": {"image": True, "txt2img": True, "video": False},
    }


def _run_model(model, fields, images=None):
    if not configured():
        raise GenerationError("CF_ACCOUNT_ID or CF_API_TOKEN is missing in .env. Add them and restart the app.")
    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/{model}"
    try:
        files = {k: (None, str(v)) for k, v in fields.items()}
        for i, img in enumerate(images or []):
            files[f"input_image_{i}"] = (f"input{i}.png", img, "image/png")
        r = requests.post(url, headers={"Authorization": f"Bearer {CF_API_TOKEN}"},
                          files=files, timeout=180)
    except requests.RequestException as e:
        raise GenerationError(f"Could not reach Cloudflare: {e}")
    if r.status_code != 200:
        raise GenerationError(f"Cloudflare error {r.status_code}: {r.text[:300]}")
    if r.headers.get("content-type", "").startswith("image/"):
        return r.content
    try:
        data = r.json()
        return base64.b64decode(data["result"]["image"])
    except Exception:
        raise GenerationError(f"Unexpected Cloudflare response: {r.text[:300]}")


def _prepare_image(path):
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        scale = min(1.0, MAX_SIDE / max(im.size))
        w = max(64, int(im.width * scale) // 8 * 8)
        h = max(64, int(im.height * scale) // 8 * 8)
        im = im.resize((w, h))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue(), w, h


def _generate(kind, prompt, source_path, denoise):
    if kind == "txt2img":
        return _run_model(CF_IMAGE_MODEL, {"prompt": prompt, "width": 1024, "height": 1024})
    paths = source_path if isinstance(source_path, (list, tuple)) else [source_path]
    paths = [p for p in paths if p][:4]  # the model accepts up to 4 input images
    if not paths:
        raise GenerationError("This needs a source image. Upload one first.")
    prepared = [_prepare_image(p) for p in paths]
    w, h = prepared[0][1], prepared[0][2]
    # image 0, image 1... in the prompt refer to the inputs in this order
    return _run_model(CF_IMAGE_MODEL, {"prompt": prompt, "width": w, "height": h},
                      images=[d for d, _, _ in prepared])


def _save(img_bytes, dest_dir, stem):
    os.makedirs(dest_dir, exist_ok=True)
    ext = ".jpg" if img_bytes[:3] == b"\xff\xd8\xff" else ".png"
    fname = f"{stem}{ext}"
    with open(os.path.join(dest_dir, fname), "wb") as fh:
        fh.write(img_bytes)
    return fname


def _run(pid, gid, kind, source_path, prompt, denoise):
    try:
        fname = _save(_generate(kind, prompt, source_path, denoise), store.generated_dir(pid), gid)
        store.update_generation(pid, gid, status="done", file=fname,
                                name=f"design_{gid[:6]}{os.path.splitext(fname)[1]}", kind="image")
    except GenerationError as e:
        store.update_generation(pid, gid, status="error", error=str(e))
    except Exception as e:
        store.update_generation(pid, gid, status="error", error=f"Unexpected error: {e}")


def start(pid, kind, asset_id, prompt, denoise=0.6):
    if kind == "video":
        raise GenerationError("Video is not supported with Cloudflare. Choose Design (image).")
    if kind != "image":
        raise GenerationError("Choose design.")
    prompt = (prompt or "").strip()
    if len(prompt) < 3:
        raise GenerationError("Write a short prompt describing what to create.")
    project = store.load(pid)
    asset = next((a for a in project["assets"] if a["id"] == asset_id), None)
    if not asset or asset["kind"] != "image":
        raise GenerationError("Pick one of the client's uploaded images as the source.")
    if not configured():
        raise GenerationError("CF_ACCOUNT_ID or CF_API_TOKEN is missing in .env.")
    denoise = min(1.0, max(0.05, float(denoise)))
    gen = store.add_generation(pid, kind, prompt, asset_id, denoise)
    source_path = os.path.join(store.files_dir(pid), asset["file"])
    threading.Thread(target=_run, args=(pid, gen["id"], kind, source_path, prompt, denoise),
                     daemon=True).start()
    return gen


def generate_blocking(kind, prompt, source_path, dest_dir, stem, denoise=0.6):
    """kind: "txt2img" or "image" (img2img). Returns the saved file name."""
    if kind == "video":
        raise GenerationError("Video is not supported with Cloudflare.")
    if kind not in SUPPORTED:
        raise GenerationError("Unknown generation type.")
    return _save(_generate(kind, prompt, source_path, denoise), dest_dir, stem)
