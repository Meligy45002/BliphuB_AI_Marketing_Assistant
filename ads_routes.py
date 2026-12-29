"""
Meta Ads routes (managers / owner only)
======================================
Read-only dashboard + explicit actions. Every created object is PAUSED:
nothing goes live without the manager publishing it in Meta Ads Manager.
"""

import os
import tempfile
import uuid

from flask import Blueprint, jsonify, request

import auth
import meta_ads
import providers
import video_maker

bp = Blueprint("ads", __name__)


def _guard(fn):
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except meta_ads.MetaError as e:
            return jsonify({"error": str(e), "meta_code": e.code,
                            "configured": meta_ads.configured()}), 502
        except providers.RouterError as e:
            return jsonify({"error": str(e)}), 502
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    wrapped.__name__ = fn.__name__
    return wrapped


def _preset(value):
    value = (value or "last_7d").strip()
    return value if value in meta_ads.DATE_PRESETS else "last_7d"


@bp.route("/api/ads/status")
@auth.manager_required
def status():
    return jsonify({"meta": meta_ads.status(), "video": video_maker.video_engine_status(),
                    "date_presets": list(meta_ads.DATE_PRESETS)})


@bp.route("/api/ads/overview")
@auth.manager_required
@_guard
def overview():
    preset = _preset(request.args.get("date_preset"))
    acct = meta_ads.account_info()
    ov = meta_ads.overview(preset, acct.get("currency", ""))
    camps = meta_ads.campaigns(preset, limit=100)
    try:
        series = meta_ads.daily_series(preset)
    except meta_ads.MetaError:
        series = []
    return jsonify({"account": acct, "overview": ov, "series": series,
                    "campaigns": camps["campaigns"],
                    "insights_error": camps.get("insights_error", ""),
                    "date_preset": preset})


@bp.route("/api/ads/campaigns")
@auth.manager_required
@_guard
def campaigns():
    preset = _preset(request.args.get("date_preset"))
    return jsonify(meta_ads.campaigns(preset))


@bp.route("/api/ads/campaigns/<cid>/status", methods=["POST"])
@auth.manager_required
@_guard
def campaign_status(cid):
    data = request.get_json(silent=True) or {}
    value = (data.get("status") or "").upper()
    return jsonify(meta_ads.set_campaign_status(cid, value))


@bp.route("/api/ads/accounts")
@auth.manager_required
@_guard
def accounts():
    return jsonify({"accounts": meta_ads.accounts()})


@bp.route("/api/ads/advice", methods=["POST"])
@auth.manager_required
@_guard
def advice():
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if len(question) < 3:
        raise ValueError("Ask a question about your ads.")
    result = meta_ads.advice(question, _preset(data.get("date_preset")),
                             auth.current_user())
    return jsonify(result)


@bp.route("/api/ads/draft", methods=["POST"])
@auth.manager_required
@_guard
def draft():
    form = request.form
    image_path = ""
    temp = None
    try:
        f = request.files.get("image")
        if f and f.filename:
            ext = os.path.splitext(f.filename)[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                raise ValueError("The ad image must be JPG, PNG or WebP.")
            temp = os.path.join(tempfile.gettempdir(), f"meta_ad_{uuid.uuid4().hex[:8]}{ext}")
            f.save(temp)
            image_path = temp
        result = meta_ads.create_draft_campaign(
            name=form.get("name"),
            daily_budget=form.get("daily_budget"),
            country=form.get("country", "EG"),
            age_min=form.get("age_min", 18),
            age_max=form.get("age_max", 65),
            primary_text=form.get("primary_text", ""),
            headline=form.get("headline", ""),
            link_url=form.get("link_url", ""),
            image_path=image_path,
            page_id=form.get("page_id", ""),
            objective=form.get("objective", "OUTCOME_TRAFFIC"),
        )
        return jsonify({"ok": True, "draft": result})
    finally:
        if temp and os.path.isfile(temp):
            try:
                os.remove(temp)
            except OSError:
                pass
