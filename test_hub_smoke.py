"""Smoke test for the company hub (uses a temporary SQLite database)."""
import os
import re
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

TMP = os.path.join(tempfile.gettempdir(), "opencode", "hubtest")
shutil.rmtree(TMP, ignore_errors=True)
os.makedirs(TMP, exist_ok=True)

import company  # noqa: E402

company.DB_PATH = os.path.join(TMP, "company.db")
company.TEAM_FILES_DIR = os.path.join(TMP, "team_files")
company.AI_FILES_DIR = os.path.join(TMP, "ai_files")

import app as appmod  # noqa: E402

appmod.app.config.update(TESTING=True)
client = appmod.app.test_client()


def csrf_from(html):
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    return m.group(1) if m else ""


def session_csrf(c):
    with c.session_transaction() as s:
        return s.get("csrf", "")


checks = []


def check(name, cond, extra=""):
    checks.append((name, bool(cond), extra))
    print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra and not cond else ""))


# Existing client portal must keep working.
r = client.get("/")
check("client portal /", r.status_code == 200, str(r.status_code))
r = client.get("/api/config")
check("client portal config", r.status_code == 200)

# Auth gating.
r = client.get("/hub")
check("/hub redirects to login", r.status_code == 302 and "/login" in r.headers.get("Location", ""), str(r.status_code))
r = client.get("/login")
check("login page (redirects to setup on first run)", r.status_code in (200, 302), str(r.status_code))
r = client.get("/setup")
check("setup page", r.status_code == 200)
setup_html = r.get_data(as_text=True)
setup_csrf = csrf_from(setup_html)

setup_code = (os.getenv("ADMIN_PASSWORD") or os.getenv("TEAM_SETUP_CODE") or "").strip()
if not setup_code:
    check("setup code configured", False, "ADMIN_PASSWORD missing in .env")
else:
    r = client.post("/setup", data={
        "csrf": setup_csrf, "code": setup_code, "name": "Test Owner",
        "username": "owner", "email": "owner@test.local",
        "password": "testpass123", "confirm": "testpass123",
    }, follow_redirects=False)
    check("create owner", r.status_code == 302 and r.headers.get("Location", "").endswith("/hub"),
          f"{r.status_code} {r.headers.get('Location')} {r.get_data(as_text=True)[:300]}")

owner_csrf = session_csrf(client)

for path in ("/hub", "/workspace", "/team", "/ads", "/connections"):
    r = client.get(path)
    check(f"page {path}", r.status_code == 200, str(r.status_code))

for path in ("/api/hub/me", "/api/hub/dashboard", "/api/team/threads",
             "/api/team/tasks", "/api/team/directory", "/api/ai/status",
             "/api/ai/threads", "/api/ads/status", "/api/hub/settings"):
    r = client.get(path)
    ok = r.status_code == 200 and r.is_json
    check(f"GET {path}", ok, f"{r.status_code} {r.get_data(as_text=True)[:200]}")

# CSRF enforcement.
r = client.post("/api/team/channels", json={"name": "Test Channel"})
check("write without CSRF blocked", r.status_code == 403, str(r.status_code))
r = client.post("/api/team/channels", json={"name": "Design team"},
                headers={"X-CSRF": owner_csrf})
check("create channel with CSRF", r.status_code == 200 and r.is_json, f"{r.status_code} {r.get_data(as_text=True)[:200]}")

# Team message.
r = client.get("/api/team/threads")
threads = r.get_json()["threads"]
check("threads listed", len(threads) >= 2, str(len(threads)))
general = next((t for t in threads if t["id"] == "channel-general"), threads[0])
r = client.post(f"/api/team/threads/{general['id']}/messages",
                json={"body": "Hello team"}, headers={"X-CSRF": owner_csrf})
check("post team message", r.status_code == 200 and r.get_json()["message"]["body"] == "Hello team",
      f"{r.status_code} {r.get_data(as_text=True)[:300]}")

# Create employee, invite, join.
r = client.post("/api/hub/users", json={
    "name": "Test Employee", "username": "employee", "role": "employee",
    "password": "testpass123",
}, headers={"X-CSRF": owner_csrf})
check("create employee", r.status_code == 200, f"{r.status_code} {r.get_data(as_text=True)[:300]}")
employee_id = r.get_json()["user"]["id"] if r.is_json else ""

r = client.post("/api/hub/invites", json={"role": "employee", "days": 7},
                headers={"X-CSRF": owner_csrf})
check("create invite", r.status_code == 200, f"{r.status_code} {r.get_data(as_text=True)[:200]}")
invite = r.get_json()["invite"] if r.is_json else {}

# Tasks.
r = client.post("/api/team/tasks", json={
    "title": "Design a poster", "details": "For the weekend offer",
    "assigned_to": employee_id, "priority": "high", "due": "2026-12-20",
}, headers={"X-CSRF": owner_csrf})
check("create task", r.status_code == 200, f"{r.status_code} {r.get_data(as_text=True)[:300]}")
task_id = r.get_json()["task"]["id"] if r.is_json else ""

# Help command avoids any network call.
r = client.post("/api/ai/chat", json={"text": "/help", "mode": "auto"},
                headers={"X-CSRF": owner_csrf})
check("ai help chat", r.status_code == 200 and r.get_json().get("message", {}).get("content"),
      f"{r.status_code} {r.get_data(as_text=True)[:300]}")

# Employee session.
emp = appmod.app.test_client()
r = emp.get("/login")
emp_csrf = csrf_from(r.get_data(as_text=True))
r = emp.post("/login", data={"csrf": emp_csrf, "login": "employee", "password": "testpass123"},
             follow_redirects=False)
check("employee login", r.status_code == 302, f"{r.status_code} {r.get_data(as_text=True)[:300]}")
emp_csrf = session_csrf(emp)

r = emp.get("/hub")
check("employee dashboard", r.status_code == 200, str(r.status_code))
r = emp.get("/ads")
check("employee blocked from ads page", r.status_code == 302, str(r.status_code))
r = emp.post("/api/ads/advice", json={"question": "hello"}, headers={"X-CSRF": emp_csrf})
check("employee blocked from ads api", r.status_code == 403, str(r.status_code))
r = emp.get("/api/hub/users")
check("employee user list hides keys", r.status_code == 200 and all("password_hash" not in u for u in r.get_json()["users"]))
r = emp.get("/api/hub/settings")
check("employee settings hides fields", r.status_code == 200 and r.get_json()["fields"] == [])

# Employee completes own task.
r = emp.patch(f"/api/team/tasks/{task_id}", json={"status": "done"},
              headers={"X-CSRF": emp_csrf})
check("employee completes own task", r.status_code == 200 and r.get_json()["task"]["status"] == "done",
      f"{r.status_code} {r.get_data(as_text=True)[:300]}")

# Employee cannot change someone else's task (assign one to the owner).
owner_id = client.get("/api/hub/me").get_json()["user"]["id"]
r = client.post("/api/team/tasks", json={"title": "Manager only task", "assigned_to": owner_id},
                headers={"X-CSRF": owner_csrf})
other_task = r.get_json()["task"]["id"] if r.is_json else ""
r = emp.patch(f"/api/team/tasks/{other_task}", json={"title": "hacked"},
              headers={"X-CSRF": emp_csrf})
check("employee cannot edit someone else's task", r.status_code == 403, str(r.status_code))

# Invite join page (fresh client).
joiner = appmod.app.test_client()
r = joiner.get(f"/join/{invite.get('code', 'x')}")
check("join page", r.status_code == 200, str(r.status_code))
join_csrf = csrf_from(r.get_data(as_text=True))
r = joiner.post(f"/join/{invite.get('code', 'x')}", data={
    "csrf": join_csrf, "name": "Invited Person", "username": "invited",
    "email": "", "password": "testpass123", "confirm": "testpass123",
}, follow_redirects=False)
check("join creates account", r.status_code == 302, f"{r.status_code} {r.get_data(as_text=True)[:300]}")

# Settings must not be mutated during tests.
print("\n--- summary ---")
failed = [c for c in checks if not c[1]]
print(f"{len(checks) - len(failed)}/{len(checks)} passed")
for name, _, extra in failed:
    print("FAILED:", name, extra)
sys.exit(1 if failed else 0)
