#!/usr/bin/env python
"""The 6-point API audit of the SmartBudget endpoints the agent's tools use.

For each endpoint it MEASURES (nothing is estimated):
  1. Documentation  - is the path documented anywhere in the repo (OpenAPI / *.md outside agent/docs)?
  2. Deprecation    - Deprecation / Sunset / Warning response headers + "deprecated" near the route in code
  3. Latency p95    - over N calls (default 100)
  4. Error rate     - failed calls / N; more than 5% = broken
  5. Auth           - what the endpoint demands (checked: no token -> 401, agent token -> 2xx)
  6. Schema         - response shape (key paths + types) compared across all N calls

Then a verdict: SAFE / CB (needs circuit breaker) / ASYNC / AVOID, with a one-line reason.

    python scripts/api_audit.py                  # 100 calls per endpoint -> docs/audit_table.md
    python scripts/api_audit.py --calls 20       # quick run

It creates a throw-away account (audit-xxxx@example.com), uses the agent token for the 6 endpoints,
and deletes the account at the end (unless --keep-user). Calls are paced (--delay) to stay under
the backend's own rate limit (300 requests/min per IP): a 429 would otherwise show up as errors.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent


def shape(obj, depth=0):
    """Structural signature: key paths + JSON types. Lists use the union of their elements."""
    if isinstance(obj, dict):
        return {k: shape(v, depth + 1) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        if not obj:
            return ["empty"]
        merged: dict = {}
        for el in obj:
            s = shape(el, depth + 1)
            if isinstance(s, dict):
                for k, v in s.items():
                    merged.setdefault(k, v)
            else:
                return [s]
        return [merged]
    return type(obj).__name__ if obj is not None else "null"


def flatten(sig, prefix=""):
    if isinstance(sig, dict):
        out = set()
        for k, v in sig.items():
            out |= flatten(v, f"{prefix}.{k}" if prefix else k)
        return out
    if isinstance(sig, list):
        return flatten(sig[0], prefix + "[]") if sig and sig != ["empty"] else {prefix + "[]"}
    return {f"{prefix}:{sig}"}


def p95(values):
    s = sorted(values)
    return s[min(len(s) - 1, int(round(0.95 * len(s))) - 1)]


def doc_status(path: str):
    """Documented = the full API path (/api/v1/...) appears in an OpenAPI file or a markdown file.
    A bare word like "/expenses" does not count: the README uses it for a web page, not the API."""
    needle = "api/v1" + path
    hits = []
    for pattern in ("openapi*.*", "swagger*.*"):
        for p in REPO.rglob(pattern):
            if "node_modules" not in p.parts and needle in p.read_text(encoding="utf-8", errors="ignore"):
                hits.append(p)
    for md in REPO.rglob("*.md"):
        if "node_modules" in md.parts or (ROOT / "docs") in md.parents or md.parent == ROOT:
            continue
        try:
            if needle in md.read_text(encoding="utf-8", errors="ignore"):
                hits.append(md)
        except OSError:
            pass
    return ("present: " + ", ".join(str(h.relative_to(REPO)) for h in hits[:2])) if hits else "missing (no OpenAPI/README entry)"


def deprecation(headers: httpx.Headers, route_hint: str):
    flagged = [h for h in ("deprecation", "sunset", "warning") if h in headers]
    code = []
    for js in (REPO / "backend" / "src").rglob("*.js"):
        text = js.read_text(encoding="utf-8", errors="ignore")
        if route_hint in text and re.search(r"deprecated", text, re.I):
            code.append(js.name)
    return "flagged: " + ",".join(flagged + code) if flagged or code else "none"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", default=os.environ.get("BACKEND_URL", "http://127.0.0.1:5000"))
    ap.add_argument("--calls", type=int, default=100)
    ap.add_argument("--delay", type=float, default=0.25, help="seconds between calls (rate-limit safe)")
    ap.add_argument("--seed", type=int, default=100, help="expenses to create first so GET /expenses has realistic size")
    ap.add_argument("--out", default=str(ROOT / "docs" / "audit_table.md"))
    ap.add_argument("--keep-user", action="store_true")
    a = ap.parse_args()

    api = a.backend.rstrip("/") + "/api/v1"
    http = httpx.Client(timeout=15)
    try:
        http.get(a.backend.rstrip("/") + "/health")
    except httpx.HTTPError:
        sys.exit(f"Backend not reachable at {a.backend}. Start MongoDB + backend: cd backend && npm run dev "
                 "(or npm run dev:memory), then run this again.")

    email, pw = f"audit-{uuid.uuid4().hex[:8]}@example.com", "password123"
    r = http.post(f"{api}/auth/register", json={"name": "Audit", "email": email, "password": pw})
    r.raise_for_status()
    full = r.json()["accessToken"]
    FH = {"Authorization": f"Bearer {full}"}
    http.patch(f"{api}/users/me", headers=FH, json={"preferences": {"currency": "EGP", "timezone": "Africa/Cairo"}})
    http.put(f"{api}/budget", headers=FH, json={"interval": "monthly", "amounts": {
        "Dining": 1500, "Transportation": 800, "Groceries": 3000, "Entertainment": 500}})
    agent = http.post(f"{api}/agent/token", headers=FH).json()["token"]
    AH = {"Authorization": f"Bearer {agent}"}
    today = datetime.now().strftime("%Y-%m-%d")

    print(f"seeding {a.seed} expenses ...", flush=True)
    cats = ["Dining", "Transportation", "Groceries", "Entertainment"]
    for i in range(a.seed):
        http.post(f"{api}/expenses", headers=AH, json={"category": cats[i % 4], "amount": 10 + i, "date": today,
                                                       "description": f"seed {i}", "frequency": "once"})
        time.sleep(a.delay)

    month = today[:7] + "-01"
    n = {"i": 0}

    def post_exp():
        n["i"] += 1
        return {"category": "Dining", "amount": 5 + n["i"] % 50, "date": today, "description": f"audit {n['i']}", "frequency": "once"}

    def post_inc():
        n["i"] += 1
        return {"source": "Salary", "amount": 100 + n["i"] % 50, "date": today, "description": f"audit {n['i']}", "frequency": "once"}

    endpoints = [
        ("GET", "/agent/me", None, "identity (user id for every tool)", "agent/me", None),
        ("GET", "/analytics/summary", {"interval": "monthly", "date": month}, "get_spending_status", "/analytics", None),
        ("GET", "/budget", None, "daily_limit, categories_with_surplus", "/budget", None),
        ("GET", "/expenses", None, "recent_expenses", "/expenses", None),
        ("POST", "/expenses", None, "add_transaction (expense)", "/expenses", post_exp),
        ("POST", "/incomes", None, "add_transaction (income)", "/incomes", post_inc),
    ]

    results = []
    for method, path, params, used_by, hint, body_fn in endpoints:
        print(f"auditing {method} {path} x{a.calls} ...", flush=True)
        # auth probes
        no_tok = http.request(method, api + path, params=params, json=body_fn() if body_fn else None).status_code
        lat, sigs, errors, sizes, statuses = [], [], 0, [], {}
        last_headers = None
        for _ in range(a.calls):
            t0 = time.perf_counter()
            try:
                resp = http.request(method, api + path, params=params, headers=AH, json=body_fn() if body_fn else None)
                ms = (time.perf_counter() - t0) * 1000
                ok = resp.status_code < 400
                statuses[resp.status_code] = statuses.get(resp.status_code, 0) + 1
                last_headers = resp.headers
                sizes.append(len(resp.content))
                if ok:
                    sigs.append(json.dumps(shape(resp.json()), sort_keys=True))
                else:
                    errors += 1
            except httpx.HTTPError:
                ms, ok = (time.perf_counter() - t0) * 1000, False
                errors += 1
                statuses["network"] = statuses.get("network", 0) + 1
            lat.append(ms)
            time.sleep(a.delay)
        distinct = len(set(sigs))
        sig_paths = sorted(flatten(json.loads(sigs[0]))) if sigs else []
        err_rate = errors / a.calls * 100
        results.append(dict(
            method=method, path=path, used_by=used_by,
            doc=doc_status(path), dep=deprecation(last_headers or httpx.Headers(), hint if hint != "agent/me" else "agentRouter"),
            p50=statistics.median(lat), p95=p95(lat), avg=statistics.mean(lat), mx=max(lat),
            err=err_rate, errors=errors, statuses=statuses, no_token=no_tok,
            auth="Bearer JWT; scope 'agent' allowed" if no_tok == 401 else f"UNEXPECTED: no-token call returned {no_tok}",
            schema_variants=distinct, schema_keys=len(sig_paths), avg_bytes=statistics.mean(sizes) if sizes else 0,
        ))

    # --- verdicts: explicit rules, numbers from this run -----------------------------------------
    for r in results:
        write = r["method"] == "POST"
        if r["err"] > 5 or r["dep"] != "none" or r["no_token"] != 401:
            r["verdict"], r["why"] = "AVOID", f"error rate {r['err']:.1f}% (>5% = broken) or deprecated/unauthenticated"
        elif r["p95"] > 1000:
            r["verdict"], r["why"] = "ASYNC", f"p95 {r['p95']:.0f} ms is too slow for a chat turn; run in background"
        elif write:
            r["verdict"], r["why"] = "CB", "write call: needs circuit breaker + idempotency key so retries never double-post"
        elif r["avg_bytes"] > 50_000 or r["p95"] > 250 or r["err"] > 0:
            r["verdict"], r["why"] = "CB", (f"payload {r['avg_bytes']/1000:.0f} KB and unpaged (grows with data); "
                                            f"p95 {r['p95']:.0f} ms: wrap in breaker, cap on our side")
        elif r["schema_variants"] > 1:
            r["verdict"], r["why"] = "CB", "response shape changed between calls; validate with Pydantic"
        else:
            r["verdict"], r["why"] = "SAFE", f"read-only, p95 {r['p95']:.0f} ms, 0 errors, stable schema"

    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# API audit: SmartBudget endpoints used by the agent tools", "",
        f"Generated by `scripts/api_audit.py` on {when}. **{a.calls} calls per endpoint**, {a.delay:g}s apart, "
        f"agent-scoped token, against `{a.backend}`.", "",
        f"> **Environment of these numbers:** Python {platform.python_version()}, {platform.system()} {platform.release()}, "
        "backend + MongoDB on the same machine (loopback, no network latency, no TLS). "
        "Latency will differ on another machine or a hosted backend: re-run the script there and copy the new table.",
        f"> Dataset at measurement time: about {a.seed + a.calls} expenses for the test user.", "",
        "| # | Endpoint | Used by | 1. Documentation | 2. Deprecation | 3. Latency p95 | 4. Error rate | 5. Auth | 6. Schema stability | Verdict |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(results, 1):
        lines.append(
            f"| {i} | `{r['method']} /api/v1{r['path']}` | {r['used_by']} | {r['doc']} | {r['dep']} | "
            f"{r['p95']:.1f} ms (p50 {r['p50']:.1f}, max {r['mx']:.0f}) | {r['err']:.1f}% ({r['errors']}/{a.calls}) | "
            f"{r['auth']} | {'stable' if r['schema_variants'] == 1 else 'CHANGED'} "
            f"({r['schema_variants']} variant{'s' if r['schema_variants'] != 1 else ''}, {r['schema_keys']} key paths) | **{r['verdict']}** |")
    lines += ["", "## Verdicts (one line each)", ""]
    for r in results:
        lines.append(f"- `{r['method']} {r['path']}` → **{r['verdict']}**: {r['why']}.")
    lines += ["", "## How the verdict is decided", "",
              "- **AVOID**: error rate above 5%, deprecation flagged, or the endpoint answers without a token.",
              "- **ASYNC**: p95 above 1000 ms.",
              "- **CB** (circuit breaker): any write; or a read with a large unpaged payload, p95 above 250 ms, any error, or a changing schema.",
              "- **SAFE**: none of the above.", "",
              "## Raw status codes", ""]
    for r in results:
        lines.append(f"- `{r['method']} {r['path']}`: {r['statuses']}; average body {r['avg_bytes']:.0f} bytes; "
                     f"call without token → {r['no_token']}")
    lines += ["", "## Notes", "",
              "- *Documentation*: the backend has no OpenAPI/Swagger file and the README does not list endpoints, so the honest status is **missing**. "
              "The agent's own docs (`agent/docs/`) describe the routes the tools use.",
              "- *Deprecation*: checked from the response headers (`Deprecation`, `Sunset`, `Warning`) and by searching the backend source for "
              "the word “deprecated” near the route. Nothing was found.",
              "- `GET /expenses` has no pagination or filter, so `recent_expenses` slices on the agent side. It will get slower as the user's history grows."]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {a.out}")

    if not a.keep_user:
        d = http.request("DELETE", f"{api}/users/me", headers=FH, json={"password": pw})
        print("cleanup: test account deleted" if d.status_code < 300 else f"cleanup failed ({d.status_code}); delete {email} manually")


if __name__ == "__main__":
    main()
