"""
BliphuB Video Studio (free, local, no GPU)
==========================================
Turns 1-6 images (AI-generated or uploaded) into a real MP4 promo video:

  * slow Ken-Burns motion + fades between scenes
  * captions and a call-to-action drawn on the video
  * free AI voiceover through edge-tts (Microsoft Edge voices, no key)
  * H.264/AAC MP4 that can be uploaded to Meta / Instagram / TikTok

Rendering happens on the CPU with Pillow + ffmpeg, so a 4 GB GPU is fine.
If no ffmpeg is installed it falls back to an animated WebP so the user still
gets a preview, and tells them how to unlock MP4.
"""

import asyncio
import glob
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from PIL import Image, ImageDraw, ImageFont, ImageFilter

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "data", "ai_files")
TMP_DIR = os.path.join(BASE_DIR, "data", "tmp")

_ARABIC = re.compile(r"[\u0600-\u06FF]")
_FFMPEG_CACHE = {"path": None, "checked": 0.0}


class VideoError(RuntimeError):
    pass


# ------------------------------------------------------------------ ffmpeg
def _candidate_ffmpeg_paths():
    env_path = os.getenv("FFMPEG_PATH", "").strip().strip('"')
    if env_path:
        yield env_path
    which = shutil.which("ffmpeg")
    if which:
        yield which
    home = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA", "")
    yield from [
        r"C:\Program Files\Wondershare\Wondershare UniConverter for Windows (CPC)\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe",
        r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
        os.path.join(home, "scoop", "apps", "ffmpeg", "current", "bin", "ffmpeg.exe"),
        os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
    ]
    for pattern in (os.path.join(local, "imageio", "ffmpeg", "*.exe"),
                    os.path.join(home, "AppData", "Local", "imageio", "ffmpeg", "*.exe")):
        yield from sorted(glob.glob(pattern), reverse=True)


def find_ffmpeg():
    now = time.time()
    if _FFMPEG_CACHE["path"] and now - _FFMPEG_CACHE["checked"] < 30:
        return _FFMPEG_CACHE["path"]
    found = None
    for path in _candidate_ffmpeg_paths():
        if path and os.path.isfile(path):
            try:
                out = subprocess.run([path, "-hide_banner", "-version"], capture_output=True,
                                     timeout=8, text=True, errors="ignore")
                if out.returncode == 0 and "ffmpeg version" in (out.stdout + out.stderr).lower():
                    found = path
                    break
            except Exception:
                continue
    if not found:
        try:
            import imageio_ffmpeg
            candidate = imageio_ffmpeg.get_ffmpeg_exe()
            if candidate and os.path.isfile(candidate):
                found = candidate
        except Exception:
            pass
    _FFMPEG_CACHE["path"] = found
    _FFMPEG_CACHE["checked"] = now
    return found


def tts_available():
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def video_engine_status():
    ff = find_ffmpeg()
    return {"ffmpeg": ff, "mp4": bool(ff), "voiceover": tts_available(),
            "fallback": "animated WebP" if not ff else ""}


# ------------------------------------------------------------------- fonts
def _font_candidates(bold=True):
    windir = os.environ.get("WINDIR", r"C:\Windows")
    names = (["arialbd.ttf", "segoeuib.ttf", "tahomabd.ttf", "calibrib.ttf"] if bold
             else ["arial.ttf", "segoeui.ttf", "tahoma.ttf", "calibri.ttf"])
    for name in names:
        path = os.path.join(windir, "Fonts", name)
        if os.path.isfile(path):
            return path
    return None


def _font(size, bold=True):
    path = _font_candidates(bold)
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)
    except Exception:
        return ImageFont.load_default()


# --------------------------------------------------------------------- TTS
def _run_async(coro):
    try:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()
    except RuntimeError:
        return asyncio.run(coro)


def synthesize(text, out_path, voice=None):
    """Free voiceover via edge-tts. Returns path or raises VideoError."""
    text = (text or "").strip()
    if not text:
        raise VideoError("Nothing to narrate.")
    if len(text) > 2500:
        text = text[:2500]
    try:
        import edge_tts
    except Exception as e:
        raise VideoError(f"Voiceover is not installed ({e}). Run: pip install edge-tts")
    voice = voice or os.getenv("TTS_VOICE", "").strip()
    if not voice:
        voice = "ar-EG-SalmaNeural" if _ARABIC.search(text) else "en-US-AriaNeural"

    async def _go():
        communicate = edge_tts.Communicate(text, voice, rate="+2%")
        await communicate.save(out_path)

    try:
        _run_async(_go())
    except Exception as e:
        raise VideoError(f"Voiceover failed (internet needed for free Edge voices): {e}")
    if not os.path.isfile(out_path) or os.path.getsize(out_path) < 500:
        raise VideoError("Voiceover produced an empty file.")
    return out_path


def _duration_seconds(path, ffmpeg):
    if ffmpeg:
        try:
            r = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                               text=True, errors="ignore", timeout=20)
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            pass
    try:  # edge-tts mono mp3 is ~48 kbps
        return max(1.0, os.path.getsize(path) / 6000.0)
    except Exception:
        return 3.0


# ----------------------------------------------------------------- drawing
def _cover(img, width, height):
    img = img.convert("RGB")
    scale = max(width / img.width, height / img.height)
    nw, nh = max(1, int(img.width * scale + 0.5)), max(1, int(img.height * scale + 0.5))
    img = img.resize((nw, nh), Image.LANCZOS)
    left = (nw - width) // 2
    top = (nh - height) // 2
    return img.crop((left, top, left + width, top + height))


def _wrap(draw, text, font, max_width):
    words = str(text or "").split()
    if not words:
        return []
    lines, line = [], ""
    for word in words:
        test = f"{line} {word}".strip()
        if draw.textlength(test, font=font) <= max_width or not line:
            line = test
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _overlay(width, height, caption, cta, index, total, title):
    """Pre-rendered RGBA overlay: gradient, brand, caption and CTA."""
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Bottom gradient for legibility.
    grad_h = int(height * 0.52)
    for y in range(grad_h):
        alpha = int(215 * (y / max(1, grad_h - 1)) ** 1.6)
        draw.line([(0, height - grad_h + y), (width, height - grad_h + y)],
                  fill=(10, 6, 18, alpha))

    # Brand mark, top-left.
    brand_font = _font(max(13, int(width * 0.026)), bold=True)
    draw.rounded_rectangle([(int(width * .05), int(height * .035)),
                            (int(width * .05) + int(width * .26), int(height * .035) + int(width * .075))],
                           radius=int(width * .018), fill=(104, 44, 142, 210))
    draw.text((int(width * .062), int(height * .048)), "BLIPHUB", font=brand_font,
              fill=(255, 255, 255, 245))

    # Slide counter, top-right.
    if total > 1:
        counter = f"{index + 1}/{total}"
        cfont = _font(max(12, int(width * 0.022)), bold=False)
        draw.text((width - int(width * .07), int(height * .045)), counter, font=cfont,
                  fill=(255, 255, 255, 200), anchor="ra")

    # Caption.
    if caption:
        size = max(20, int(width * (0.055 if len(caption) < 70 else 0.048)))
        font = _font(size, bold=True)
        lines = _wrap(draw, caption, font, int(width * 0.86))[:4]
        line_h = int(size * 1.22)
        y = height - int(height * 0.10) - line_h * len(lines)
        for line in lines:
            draw.text((int(width * .06), y), line, font=font, fill=(255, 255, 255, 250))
            y += line_h

    # CTA pill on the final scene.
    if cta and index == total - 1:
        cfont = _font(max(15, int(width * 0.032)), bold=True)
        tw = draw.textlength(cta, font=cfont)
        pad = int(width * 0.035)
        bw, bh = tw + pad * 2, int(width * 0.10)
        x, y = int(width * .06), int(height * .075)
        draw.rounded_rectangle([(x, y), (x + bw, y + bh)], radius=bh // 2,
                               fill=(78, 205, 196, 245))
        draw.text((x + pad, y + bh // 2), cta, font=cfont, fill=(8, 40, 38, 255), anchor="lm")

    return overlay


def _frame_from(img, width, height, progress, direction=1):
    """Ken-Burns crop: zoom in/out with a gentle horizontal drift."""
    zoom = 1.02 + 0.09 * (progress if direction >= 0 else (1 - progress))
    sw, sh = img.size
    cw, ch = int(sw / zoom), int(sh / zoom)
    cx = sw / 2 + int(sw * 0.02 * (progress - 0.5) * 2 * direction)
    cy = sh / 2
    left = max(0, min(sw - cw, int(cx - cw / 2)))
    top = max(0, min(sh - ch, int(cy - ch / 2)))
    crop = img.crop((left, top, left + cw, top + ch)).resize((width, height), Image.BILINEAR)
    return crop


def _fade(img, factor):
    if factor >= 1.0:
        return img
    black = Image.new("RGB", img.size, (8, 5, 14))
    return Image.blend(black, img, max(0.0, min(1.0, factor)))


def _render_frames(images, captions, cta, title, width, height, fps, seconds_per_scene,
                   ffmpeg_path, audio_path=None, total_duration=None):
    total = len(images)
    fade_frames = max(3, int(fps * 0.35))
    overlays = [_overlay(width, height, captions[i] if i < len(captions) else "",
                         cta, i, total, title) for i in range(total)]

    # Fit audio: stretch/squeeze the visual timeline to the narration.
    if audio_path and total_duration:
        per_scene = max(2.2, (total_duration + 0.6) / total)
    else:
        per_scene = seconds_per_scene
    per_scene = min(9.0, per_scene)
    frames_per_scene = max(8, int(per_scene * fps))

    os.makedirs(TMP_DIR, exist_ok=True)
    frames_dir = tempfile.mkdtemp(prefix="frames_", dir=TMP_DIR)
    output_path = os.path.join(TMP_DIR, f"out_{uuid.uuid4().hex[:10]}.mp4") if ffmpeg_path else None
    fallback_frames = []
    total_frames = 0
    try:
        for i, path in enumerate(images):
            with Image.open(path) as raw:
                base = _cover(raw, int(width * 1.18), int(height * 1.18))
            direction = 1 if i % 2 == 0 else -1
            for f in range(frames_per_scene):
                progress = f / max(1, frames_per_scene - 1)
                frame = _frame_from(base, width, height, progress, direction)
                frame = frame.convert("RGBA")
                frame.alpha_composite(overlays[i])
                frame = frame.convert("RGB")
                # soft fades at scene edges
                if f < fade_frames:
                    frame = _fade(frame, 0.25 + 0.75 * (f / max(1, fade_frames)))
                elif f > frames_per_scene - fade_frames:
                    frame = _fade(frame, 0.25 + 0.75 * ((frames_per_scene - f) / max(1, fade_frames)))
                total_frames += 1
                if ffmpeg_path:
                    frame.save(os.path.join(frames_dir, f"f_{total_frames:06d}.jpg"),
                               "JPEG", quality=90)
                elif len(fallback_frames) < 150:
                    fallback_frames.append(frame.resize((width, height), Image.BILINEAR))

        if ffmpeg_path:
            cmd = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
                   "-f", "image2", "-framerate", str(fps), "-start_number", "1",
                   "-i", os.path.join(frames_dir, "f_%06d.jpg")]
            if audio_path:
                cmd += ["-i", audio_path]
            cmd += ["-vf", f"scale={width * 2}:{height * 2}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                    "-pix_fmt", "yuv420p"]
            if audio_path:
                cmd += ["-c:a", "aac", "-b:a", "128k", "-shortest"]
            cmd += ["-movflags", "+faststart", output_path]
            creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, errors="ignore",
                                   timeout=600, creationflags=creation)
            except subprocess.TimeoutExpired:
                raise VideoError("Video rendering timed out.")
            if r.returncode != 0:
                raise VideoError(f"ffmpeg failed ({r.returncode}): {(r.stderr or '')[-800:]}")
            return {"engine": "ffmpeg", "path": output_path, "duration": total_frames / fps,
                    "frames": total_frames}
        return {"engine": "webp", "frames_list": fallback_frames,
                "duration": total_frames / fps, "frames": total_frames}
    finally:
        shutil.rmtree(frames_dir, ignore_errors=True)


# ------------------------------------------------------------------- main
def make_promo_video(images, out_path, scenes=None, cta="", title="", voice=None,
                     size=(1080, 1920), seconds_per_scene=3.2, fps=20, use_voice=True):
    """Render a promo video from images.

    images: list of file paths (1-6)
    scenes: caption per image (optional)
    voice:  TTS voice name; pass "" to disable narration
    size:   output (w,h): 1080x1920 (reel), 1080x1080 (square), 1920x1080 (landscape)

    Returns {path, engine, fallback, voiceover, duration, warning}.
    """
    images = [p for p in (images or []) if p and os.path.isfile(p)]
    if not images:
        raise VideoError("Add at least one image before creating a video.")
    images = images[:6]
    scenes = [str(s or "").strip() for s in (scenes or [])][:len(images)]
    while len(scenes) < len(images):
        scenes.append("")
    width, height = int(size[0]), int(size[1])
    if width % 2 or height % 2:
        raise VideoError("Video dimensions must be even.")
    render_w, render_h = width // 2, height // 2
    ffmpeg_path = find_ffmpeg()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    narration = (voice or "").strip() or " ".join(s for s in scenes if s)
    if cta:
        narration = f"{narration}. {cta}".strip(". ")
    if voice == "":
        use_voice = False
    audio_path = None
    audio_duration = None
    warning = ""
    if use_voice and tts_available() and len(narration) > 3:
        try:
            audio_path = os.path.join(TMP_DIR, f"voice_{int(time.time()*1000)}.mp3")
            os.makedirs(TMP_DIR, exist_ok=True)
            synthesize(narration, audio_path, voice=voice or None)
            audio_duration = _duration_seconds(audio_path, ffmpeg_path)
        except VideoError as e:
            warning = str(e)
            audio_path = None
            audio_duration = None
    elif use_voice and not tts_available():
        warning = "Voiceover is off (run: pip install edge-tts)."

    result = _render_frames(images, scenes, cta, title, render_w, render_h, fps,
                            seconds_per_scene, ffmpeg_path, audio_path, audio_duration)

    if result["engine"] == "ffmpeg":
        shutil.move(result["path"], out_path)
        engine = "ffmpeg"
        fallback = False
    else:
        frames = result["frames_list"]
        if not frames:
            raise VideoError("Could not render any frames.")
        out_path = os.path.splitext(out_path)[0] + ".webp"
        frames[0].save(out_path, format="WEBP", save_all=True, append_images=frames[1:],
                       duration=int(1000 / max(1, min(fps, 12))), loop=0, quality=82, method=4)
        engine = "webp"
        fallback = True
        warning = (warning + " " if warning else "") + \
                  "MP4 needs ffmpeg: install it (winget install Gyan.FFmpeg) or set FFMPEG_PATH in .env."
    if audio_path and os.path.isfile(audio_path):
        try:
            os.remove(audio_path)
        except Exception:
            pass
    return {"path": out_path, "engine": engine, "fallback": fallback,
            "voiceover": bool(audio_path), "duration": round(result["duration"], 1),
            "warning": warning.strip(), "size": os.path.getsize(out_path)}


def thumbnail(image_path, out_path, size=(540, 540)):
    with Image.open(image_path) as img:
        _cover(img, size[0], size[1]).save(out_path, "JPEG", quality=88)
    return out_path
