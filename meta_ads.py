"""
Meta Ads integration (Facebook / Instagram ads)
===============================================
Read-only analytics + safe, explicit actions through the Meta Marketing API.

What it can do
  * account overview (spend, impressions, clicks, CTR, CPC, results, ROAS)
  * campaign list with live insights for a chosen date range
  * pause / resume a campaign (you confirm in the UI)
  * create a *paused draft* campaign + ad set (+ ad & creative when a Page and
    image are supplied) so you can review it in Ads Manager before publishing
  * AI strategist: sends the real numbers to the best model for advice

Setup (free):
  1. Create a Meta app / use the Graph API Explorer.
  2. Generate an access token with: ads_read, ads_management, pages_show_list,
     pages_manage_ads, business_management (and read_insights if offered).
     For long-term use, generate a System User token in Meta Business Settings.
  3. Put it in Connections (or .env): META_ACCESS_TOKEN, META_AD_ACCOUNT_ID
     (e.g. 1234567890 or act_1234567890), and META_PAGE_ID if you want the app
     to create ad creatives.

Nothing is ever published automatically: every object is created PAUSED.
"""

import base64
import json
import os
import re
from urllib.parse import quote

import requests

import providers

API_VERSION = os.getenv("META_API_VERSION", "v23.0").strip() or "v23.0"
GRAPH = "https://graph.facebook.com"
ACCOUNT_STATUS = {1: "Active", 2: "Disabled", 3: "Unsettled", 7: "Pending review",
                  8: "Pending closure", 9: "In grace period", 100: "Pending closure",
                  101: "Closed"}
DATE_PRESETS = ("today", "yesterday", "last_3d", "last_7d", "last_14d", "last_28d",
                "last_30d", "this_month", "last_month")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,}")


class MetaError(RuntimeError):
    def __init__(self, message, code=None, detail=None, step=None, partial=None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {}
        self.step = step
        self.partial = partial or {}


def _token():
    return providers.env("META_ACCESS_TOKEN")


def _account_raw():
    raw = providers.env("META_AD_ACCOUNT_ID").replace(" ", "")
    if not raw:
        return ""
    if not raw.startswith("act_"):
        raw = "act_" + re.sub(r"[^0-9]", "", raw)
    return raw


def _version():
    v = providers.env("META_API_VERSION", API_VERSION)
    if not v.startswith("v"):
        v = "v" + v
    return v


def configured():
    return bool(_token() and _account_raw())


def status():
    has_token, has_account = bool(_token()), bool(_account_raw())
    return {
        "configured": has_token and has_account,
        "has_token": has_token,
        "has_account": has_account,
        "account_id": _account_raw(),
        "api_version": _version(),
        "page_id": providers.env("META_PAGE_ID"),
        "date_presets": list(DATE_PRESETS),
    }


def _hint(code, subcode, message):
    message = message or ""
    hints = []
    if code == 190 or "session has expired" in message.lower() or "access token" in message.lower():
        hints.append("Your Meta access token is invalid or expired. Create a new long-lived/system-user token.")
    if code in (200, 10, 294) or "permission" in message.lower():
        hints.append("The token is missing a permission. It needs ads_read and ads_management "
                     "(plus pages_show_list, pages_manage_ads for creatives).")
    if code == 17 or "user request limit" in message.lower():
        hints.append("Meta rate limit reached. Wait a few minutes and try again.")
    if code == 100:
        hints.append("Meta rejected a parameter. Check the account id, budget, country and links.")
    if code == 270 or "development mode" in message.lower():
        hints.append("The Meta app is in development mode. Add the ad account / user as a tester "
                     "or switch the app to Live in the Meta developer dashboard.")
    return (" " + " ".join(hints)) if hints else ""


def _clean(text):
    text = _TOKEN_RE.sub("•••", str(text or ""))
    return text[:600]


def _request(method, path, params=None, data=None, timeout=45):
    if not _token():
        raise MetaError("Meta access token is missing. Add META_ACCESS_TOKEN in Connections.")
    if not _account_raw():
        raise MetaError("Meta ad account id is missing. Add META_AD_ACCOUNT_ID in Connections.")
    url = f"{GRAPH}/{_version()}/{path.lstrip('/')}"
    params = dict(params or {})
    params["access_token"] = _token()
    try:
        if method == "GET":
            r = requests.get(url, params=params, timeout=timeout)
        else:
            r = requests.post(url, params=params, data=data or {}, timeout=timeout)
    except requests.RequestException as e:
        raise MetaError(f"Could not reach Meta ({e.__class__.__name__}). Check the internet connection.")
    try:
        body = r.json()
    except Exception:
        raise MetaError(f"Meta returned an unexpected response (HTTP {r.status_code}).")
    if r.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
        err = body.get("error", {}) if isinstance(body, dict) else {}
        code = err.get("code")
        subcode = err.get("error_subcode")
        message = _clean(err.get("message") or f"HTTP {r.status_code}")
        raise MetaError(f"Meta error {code or r.status_code}: {message}"
                        f"{_hint(code, subcode, message)}",
                        code=code, detail=err)
    return body


def test_connection():
    info = account_info()
    return {"ok": True, "account": info}


def account_info():
    body = _request("GET", _account_raw(),
                    {"fields": "name,currency,account_status,amount_spent,balance,"
                               "timezone_name,business_name,min_daily_budget"})
    status_code = body.get("account_status")
    return {
        "id": body.get("id", _account_raw()),
        "name": body.get("name", ""),
        "currency": body.get("currency", ""),
        "account_status": status_code,
        "status_label": ACCOUNT_STATUS.get(status_code, str(status_code or "")),
        "amount_spent": _money(body.get("amount_spent"), body.get("currency")),
        "balance": _money(body.get("balance"), body.get("currency")),
        "timezone": body.get("timezone_name", ""),
        "business_name": body.get("business_name", ""),
        "min_daily_budget": body.get("min_daily_budget"),
    }


def _money(value, currency=""):
    try:
        return {"value": float(value) / 100.0, "currency": currency or ""}
    except (TypeError, ValueError):
        return {"value": 0.0, "currency": currency or ""}


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _actions_list(actions):
    out = {}
    for a in actions or []:
        if isinstance(a, dict) and a.get("action_type"):
            out[a["action_type"]] = _num(a.get("value"))
    return out


def _metrics(item):
    actions = _actions_list(item.get("actions"))
    values = _actions_list(item.get("action_values"))
    purchases = (actions.get("omni_purchase") or actions.get("purchase")
                 or actions.get("offsite_conversion.fb_pixel_purchase") or 0)
    value = (values.get("omni_purchase") or values.get("purchase")
             or values.get("offsite_conversion.fb_pixel_purchase") or 0)
    leads = (actions.get("lead") or actions.get("onsite_conversion.lead_grouped") or 0)
    link_clicks = actions.get("link_click", 0)
    messages = actions.get("onsite_conversion.messaging_conversation_started_7d", 0)
    if purchases:
        results, label = purchases, "Purchases"
    elif leads:
        results, label = leads, "Leads"
    elif messages:
        results, label = messages, "Messages"
    elif link_clicks:
        results, label = link_clicks, "Link clicks"
    else:
        results, label = 0, "Results"
    spend = _num(item.get("spend"))
    return {
        "spend": round(spend, 2),
        "impressions": int(_num(item.get("impressions"))),
        "clicks": int(_num(item.get("clicks"))),
        "reach": int(_num(item.get("reach"))),
        "frequency": round(_num(item.get("frequency")), 2),
        "ctr": round(_num(item.get("ctr")), 3),
        "cpc": round(_num(item.get("cpc")), 2),
        "cpm": round(_num(item.get("cpm")), 2),
        "results": round(results, 2),
        "results_label": label,
        "purchases": purchases,
        "purchase_value": round(value, 2),
        "leads": leads,
        "link_clicks": link_clicks,
        "messages": messages,
        "roas": round(value / spend, 2) if spend else 0.0,
    }


def overview(date_preset="last_7d", currency=""):
    if date_preset not in DATE_PRESETS:
        date_preset = "last_7d"
    body = _request("GET", f"{_account_raw()}/insights", {
        "date_preset": date_preset,
        "fields": "spend,impressions,clicks,ctr,cpc,cpm,reach,frequency,actions,action_values",
        "limit": 1,
    })
    rows = body.get("data") or []
    metrics = _metrics(rows[0]) if rows else _metrics({})
    return {"date_preset": date_preset, **metrics}


def daily_series(date_preset="last_7d"):
    if date_preset not in DATE_PRESETS:
        date_preset = "last_7d"
    body = _request("GET", f"{_account_raw()}/insights", {
        "date_preset": date_preset,
        "fields": "spend,impressions,clicks,ctr",
        "time_increment": 1,
        "limit": 90,
    })
    out = []
    for row in body.get("data") or []:
        out.append({
            "date": row.get("date_start", ""),
            "spend": round(_num(row.get("spend")), 2),
            "impressions": int(_num(row.get("impressions"))),
            "clicks": int(_num(row.get("clicks"))),
            "ctr": round(_num(row.get("ctr")), 3),
        })
    return out


def campaigns(date_preset="last_7d", limit=100):
    if date_preset not in DATE_PRESETS:
        date_preset = "last_7d"
    body = _request("GET", f"{_account_raw()}/campaigns", {
        "fields": "id,name,status,effective_status,objective,daily_budget,lifetime_budget,"
                  "created_time,start_time,stop_time",
        "limit": int(limit),
    })
    items = body.get("data") or []
    insights = {}
    try:
        ib = _request("GET", f"{_account_raw()}/insights", {
            "level": "campaign",
            "date_preset": date_preset,
            "fields": "campaign_id,campaign_name,spend,impressions,clicks,ctr,cpc,cpm,reach,"
                      "frequency,actions,action_values",
            "limit": 300,
        })
        for row in ib.get("data") or []:
            insights[row.get("campaign_id")] = _metrics(row)
    except MetaError as e:
        # Campaign list still useful if insights are not permitted.
        insights["_error"] = str(e)

    out = []
    for c in items:
        budget = c.get("daily_budget") or c.get("lifetime_budget")
        try:
            budget_value = round(float(budget) / 100.0, 2)
        except (TypeError, ValueError):
            budget_value = 0.0
        metrics = insights.get(c.get("id")) or _metrics({})
        out.append({
            "id": c.get("id"), "name": c.get("name", ""),
            "status": c.get("status", ""), "effective_status": c.get("effective_status", ""),
            "objective": c.get("objective", ""),
            "budget": budget_value,
            "budget_type": "daily" if c.get("daily_budget") else ("lifetime" if c.get("lifetime_budget") else ""),
            "created_time": c.get("created_time", ""),
            **metrics,
        })
    out.sort(key=lambda x: (-x["spend"], x["name"].lower()))
    return {"campaigns": out, "insights_error": insights.get("_error", "")}


def set_campaign_status(campaign_id, new_status):
    if new_status not in ("ACTIVE", "PAUSED"):
        raise ValueError("Status must be ACTIVE or PAUSED.")
    cid = re.sub(r"[^0-9]", "", str(campaign_id or ""))
    if not (5 <= len(cid) <= 30):
        raise ValueError("Invalid campaign id.")
    body = _request("POST", cid, data={"status": new_status})
    return {"id": cid, "status": body.get("status", new_status), "success": bool(body.get("success", True))}


def accounts():
    """Ad accounts the current token can see (helps find the right id)."""
    body = _request("GET", "me/adaccounts",
                    {"fields": "account_id,name,currency,account_status", "limit": 50})
    return body.get("data") or []


def _upload_image(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    b64 = base64.b64encode(raw).decode("ascii")
    body = _request("POST", f"{_account_raw()}/adimages", {"bytes": b64})
    images = body.get("images") or {}
    if not images:
        raise MetaError("Meta did not accept the image upload.")
    first = next(iter(images.values()))
    return first.get("hash")


def create_draft_campaign(name, daily_budget, country="EG", age_min=18, age_max=65,
                          primary_text="", headline="", link_url="", image_path=None,
                          page_id="", objective="OUTCOME_TRAFFIC", currency="USD"):
    """Create a fully paused campaign draft. Nothing is published.

    Returns {campaign, adset, creative, ad, note, steps}
    """
    name = (name or "").strip()[:120]
    if len(name) < 3:
        raise ValueError("Give the campaign a name.")
    try:
        budget = float(daily_budget)
    except (TypeError, ValueError):
        raise ValueError("Daily budget must be a number.")
    if budget < 1:
        raise ValueError("Daily budget must be at least 1 (in your ad account currency).")
    country = re.sub(r"[^A-Za-z]", "", country or "EG").upper()[:2] or "EG"
    age_min = max(13, min(65, int(age_min or 18)))
    age_max = max(age_min, min(65, int(age_max or 65)))
    if not link_url.startswith(("http://", "https://")):
        raise ValueError("Add a valid website link (https://...).")
    if primary_text and len(primary_text) > 2000:
        primary_text = primary_text[:2000]
    if headline and len(headline) > 200:
        headline = headline[:200]
    page_id = (page_id or providers.env("META_PAGE_ID") or "").strip()

    steps = {}
    campaign = _request("POST", f"{_account_raw()}/campaigns", data={
        "name": f"{name} (draft)",
        "objective": objective if objective in ("OUTCOME_TRAFFIC", "OUTCOME_AWARENESS",
                                                "OUTCOME_ENGAGEMENT", "OUTCOME_LEADS",
                                                "OUTCOME_SALES") else "OUTCOME_TRAFFIC",
        "status": "PAUSED",
        "special_ad_categories": "[]",
        "buying_type": "AUCTION",
    })
    steps["campaign"] = campaign.get("id")

    targeting = {
        "geo_locations": {"countries": [country]},
        "age_min": age_min,
        "age_max": age_max,
        "publisher_platforms": ["facebook", "instagram"],
    }
    adset = _request("POST", f"{_account_raw()}/adsets", data={
        "name": f"{name} - ad set (draft)",
        "campaign_id": campaign["id"],
        "daily_budget": str(int(round(budget * 100))),
        "billing_event": "IMPRESSIONS",
        "optimization_goal": "LINK_CLICKS" if objective == "OUTCOME_TRAFFIC" else "REACH",
        "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
        "destination_type": "WEBSITE",
        "targeting": json.dumps(targeting),
        "status": "PAUSED",
    })
    steps["adset"] = adset.get("id")

    note = "Created as PAUSED drafts. Review everything in Meta Ads Manager, then publish when ready."
    creative = ad = None
    if page_id and image_path and os.path.isfile(image_path):
        image_hash = _upload_image(image_path)
        story = {
            "page_id": page_id,
            "link_data": {
                "message": primary_text or name,
                "link": link_url,
                "name": headline or name,
                "image_hash": image_hash,
                "call_to_action": {"type": "LEARN_MORE"},
            },
        }
        creative = _request("POST", f"{_account_raw()}/adcreatives", data={
            "name": f"{name} - creative (draft)",
            "object_story_spec": json.dumps(story),
        })
        steps["creative"] = creative.get("id")
        ad = _request("POST", f"{_account_raw()}/ads", data={
            "name": f"{name} - ad (draft)",
            "adset_id": adset["id"],
            "creative": json.dumps({"creative_id": creative["id"]}),
            "status": "PAUSED",
        })
        steps["ad"] = ad.get("id")
    elif not page_id:
        note += (" To let the app build the ad creative too, add META_PAGE_ID in Connections "
                 "(your Facebook Page id).")
    elif not image_path:
        note += " Upload a creative image to have the ad built automatically."

    return {
        "campaign": {"id": campaign.get("id"), "name": f"{name} (draft)"},
        "adset": {"id": adset.get("id")},
        "creative": {"id": creative.get("id")} if creative else None,
        "ad": {"id": ad.get("id")} if ad else None,
        "note": note, "steps": steps,
    }


# ------------------------------------------------------------- AI advisor
_ADVICE_SYSTEM = """You are BliphuB's senior Meta Ads strategist. You advise a small company's
managers using their REAL Meta Ads account data. Be concrete and commercial.

Rules:
- Ground every number you mention in the supplied data. Never invent figures.
- If the data is thin, say what to measure next.
- Give a short diagnosis, then 3-6 prioritised actions, each with the expected effect.
- Explain WHY, using the metrics (CTR, CPC, CPM, frequency, results, ROAS, spend).
- Flag wasted spend and obvious creative/audience problems.
- Reply in the user's language (Arabic or English). Keep it under 400 words unless asked for more.
- Format: short paragraphs, bullets, **bold** lead-ins. No code blocks.
- You can suggest budgets, audiences, creative angles, tests and next steps, but never claim
  you changed anything in the account."""


def advice(question, date_preset="last_7d", user=None):
    """Ask the best available model to analyse the live account."""
    if not configured():
        raise MetaError("Meta Ads is not connected yet. Add META_ACCESS_TOKEN and "
                        "META_AD_ACCOUNT_ID in Connections.")
    acct = account_info()
    ov = overview(date_preset, acct.get("currency", ""))
    camps = campaigns(date_preset, limit=60)
    lines = [
        f"Account: {acct['name']} ({acct['id']}) · {acct['currency']} · {acct['status_label']}",
        f"Range: {date_preset}",
        "Overview: " + json.dumps(ov, ensure_ascii=False),
        "Campaigns:",
    ]
    for c in camps["campaigns"][:25]:
        lines.append("- " + json.dumps({
            "name": c["name"], "status": c.get("effective_status") or c["status"],
            "objective": c["objective"], "budget": c["budget"], "budget_type": c["budget_type"],
            "spend": c["spend"], "impressions": c["impressions"], "clicks": c["clicks"],
            "ctr": c["ctr"], "cpc": c["cpc"], "cpm": c["cpm"], "frequency": c["frequency"],
            "results": c["results"], "results_label": c["results_label"],
            "purchases": c["purchases"], "purchase_value": c["purchase_value"], "roas": c["roas"],
        }, ensure_ascii=False))
    if camps.get("insights_error"):
        lines.append("Insights warning: " + camps["insights_error"][:300])
    who = ""
    if user:
        who = f"\nThe manager asking is {user.get('name')} ({user.get('role')})."
    messages = [
        {"role": "system", "content": _ADVICE_SYSTEM + who},
        {"role": "user", "content": f"Question:\n{question.strip()}\n\nLive Meta Ads data:\n" + "\n".join(lines)},
    ]
    result = providers.chat(messages, task="analysis", max_tokens=1200, temperature=0.5, timeout=100)
    return {
        "answer": result["text"],
        "provider": result["provider"], "provider_label": result["provider_label"],
        "model": result["model"], "free": result["free"],
        "snapshot": {"account": acct, "overview": ov,
                     "campaigns": camps["campaigns"], "date_preset": date_preset},
        "attempts": result.get("attempts", []),
    }
