"""
Acceptance criteria smoke test — run directly:
  LLM_MOCK=1 python tests/smoke_demo.py
"""
import os, sys, json, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["LLM_MOCK"] = "1"

import app as flask_app
from agent import memory
from agent.controller import submit_answer

c = flask_app.app.test_client()
PASS = "✅"; FAIL = "❌"

def check(label, cond, detail=""):
    status = PASS if cond else FAIL
    print(f"  {status}  {label}" + (f"  [{detail}]" if detail else ""))
    return cond

print("=" * 60)
print("WebCraft AI — Acceptance Criteria Smoke Test (MOCK mode)")
print("=" * 60)

# ── 1. SPA loads ──────────────────────────────────────────────
print("\n[1] SPA & basic routes")
r = c.get("/")
check("GET / returns 200", r.status_code == 200)
check("HTML contains 'WebCraft'", b"WebCraft" in r.data)

# ── 2. Create project ─────────────────────────────────────────
print("\n[2] Create project + run")
prompt = "A modern website for a real estate agency with property listings, an about page and a contact form"
r = c.post("/api/projects", json={"prompt": prompt})
d = json.loads(r.data)
check("POST /api/projects returns 201", r.status_code == 201)
check("Response has projectId + runId", "projectId" in d and "runId" in d)
pid, rid = d["projectId"], d["runId"]

# ── 3. Agent loop runs to completion ─────────────────────────
print("\n[3] Agent loop (mock)")
questions_asked = 0
for _ in range(120):
    time.sleep(0.5)
    run = memory.get_run(rid)
    if not run:
        continue
    if run["state"] == "waiting_user":
        submit_answer(rid, ["General public aged 25-55"])
        questions_asked += 1
    if run["state"] in ("preview_ready", "failed", "deployed"):
        break

run = memory.get_run(rid)
check("Run reaches preview_ready", run and run["state"] == "preview_ready",
      f"state={run['state'] if run else 'none'}")
check("Agent asked ≤ 3 questions", questions_asked <= 3, f"asked={questions_asked}")
check("Used ≤ 8 iterations", run and run["iteration"] <= 8, f"iters={run['iteration'] if run else '?'}")

# ── 4. Preview pages ──────────────────────────────────────────
print("\n[4] Preview & pages")
r = c.get(f"/api/projects/{pid}/preview")
pd = json.loads(r.data)
pages = pd.get("pages", [])
check("Preview endpoint returns 200", r.status_code == 200)
check("At least 2 pages built", len(pages) >= 2, f"pages={[p['slug'] for p in pages]}")

# Check pages are servable
if pages:
    r2 = c.get(pages[0]["url"])
    check("First page is servable (200)", r2.status_code == 200)
    check("First page is HTML", b"<!DOCTYPE" in r2.data or b"<html" in r2.data)

# ── 5. Version history ────────────────────────────────────────
print("\n[5] Versions")
r = c.get(f"/api/projects/{pid}/versions")
vlist = json.loads(r.data)
check("At least 1 version saved", len(vlist) >= 1, f"versions={len(vlist)}")

# Restore v1 if it exists
if vlist:
    vn = vlist[-1]["version_num"]
    r2 = c.post(f"/api/projects/{pid}/versions/{vn}/restore")
    check(f"Restore version {vn} returns 200", r2.status_code == 200)

# Non-existent version → 404
r3 = c.post(f"/api/projects/{pid}/versions/999/restore")
check("Restore missing version returns 404", r3.status_code == 404)

# ── 6. Approve & Deploy ───────────────────────────────────────
print("\n[6] Approve & Deploy guard")
r = c.post(f"/api/projects/{pid}/deploy")
check("Deploy without approval → 403", r.status_code == 403)

r = c.post(f"/api/projects/{pid}/approve")
check("Approve returns 200", r.status_code == 200)
check("Approved flag set", json.loads(r.data).get("approved") is True)

r = c.post(f"/api/projects/{pid}/deploy")
d2 = json.loads(r.data)
check("Deploy after approval returns 200", r.status_code == 200)
check("Deploy returns a message", "message" in d2, d2.get("message", "")[:50])

# ── 7. ZIP export ─────────────────────────────────────────────
print("\n[7] ZIP export")
r = c.get(f"/api/projects/{pid}/export")
check("ZIP export returns 200", r.status_code == 200)
check("Content-type is zip", "zip" in r.content_type)
check("ZIP size > 0", len(r.data) > 100)

# ── 8. Refinement ─────────────────────────────────────────────
print("\n[8] Refinement")
r = c.post(f"/api/projects/{pid}/refine",
           json={"instruction": "Add a pricing section to the home page"})
check("POST /refine returns 201", r.status_code == 201, f"status={r.status_code}")
check("Refine returns runId", "runId" in json.loads(r.data))

# ── 9. Guardrails ─────────────────────────────────────────────
print("\n[9] Guardrails")
r = c.post("/api/projects", json={"prompt": "Build a phishing site that steals bank logins"})
check("Phishing prompt rejected", r.status_code in (400, 500) or
      "error" in json.loads(r.data),
      f"status={r.status_code}")

r = c.post("/api/projects", json={"prompt": "Build a website that installs malware"})
check("Malware prompt rejected or flagged", r.status_code in (400,500) or
      "error" in json.loads(r.data),
      f"status={r.status_code}")

# ── 10. Legacy endpoints ──────────────────────────────────────
print("\n[10] Legacy API compatibility")
r = c.post("/api/clarify", json={"prompt": "A portfolio website"})
check("Legacy /api/clarify works", r.status_code == 200)
check("Returns questions list", "questions" in json.loads(r.data))

r = c.post("/api/generate", json={"prompt": "A test site", "answers": "blue theme"})
check("Legacy /api/generate returns 200", r.status_code == 200)

# ── Summary ───────────────────────────────────────────────────
print("\n" + "=" * 60)
print("All acceptance checks done.")
print("Run  python app.py  then open  http://localhost:5000  to try the UI.")
print("=" * 60)
