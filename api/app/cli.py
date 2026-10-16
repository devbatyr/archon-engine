from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

BASE = os.environ.get("ARCHON_URL", "http://127.0.0.1:8088")
DONE = {"ready", "partial", "failed"}


def client() -> httpx.Client:
    headers = {}
    if os.environ.get("ARCHON_API_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['ARCHON_API_TOKEN']}"
    if os.environ.get("ARCHON_OWNER"):
        headers["X-Archon-Owner"] = os.environ["ARCHON_OWNER"]
    return httpx.Client(base_url=BASE, timeout=httpx.Timeout(600.0, connect=10.0), headers=headers)


def check(r: httpx.Response) -> dict | list | str:
    if r.status_code >= 400:
        print(f"HTTP {r.status_code}: {r.text}", file=sys.stderr)
        sys.exit(1)
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text


def show(p: dict) -> None:
    print(f"project {p['id']}  [{p['status']}]  {p['name']}")
    for t, st in p["diagrams"].items():
        st = st if isinstance(st, dict) else {"status": st}
        extra = f" v{st['current_version']}" if st.get("current_version") else ""
        err = f"  ! {st['last_error'].splitlines()[0]}" if st.get("last_error") else ""
        print(f"  {t:20s} {st['status']}{extra}{err}")
    for w in p.get("warnings", []):
        print(f"  warning: {w}")
    if p.get("error"):
        print(f"  error: {p['error']}")


def job_line(j: dict) -> str:
    pos = f" position={j['position']}" if j.get("position") else ""
    err = f"  ! {j['error']}" if j.get("error") else ""
    return f"{j['id']}  {j['kind']:15s} {j['status']:8s}{pos} {j['created_at']}{err}"


def wait(c: httpx.Client, pid: str, interval: float = 3.0) -> dict:
    last = ""
    while True:
        p = check(c.get(f"/projects/{pid}"))
        line = " ".join(f"{k[:6]}={v['status']}" for k, v in p["diagrams"].items())
        if line != last:
            print(f"[{p['status']}] {line}", flush=True)
            last = line
        if p["status"] in DONE:
            return p
        time.sleep(interval)


def main() -> None:
    ap = argparse.ArgumentParser(prog="archon", description="Archon Engine CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health")
    sub.add_parser("list")
    s = sub.add_parser("create"); s.add_argument("--prompt", required=True); s.add_argument("--research", required=True)
    s.add_argument("--name"); s.add_argument("--no-wait", action="store_true")
    s = sub.add_parser("status"); s.add_argument("id"); s.add_argument("--wait", action="store_true")
    s = sub.add_parser("regenerate"); s.add_argument("id"); s.add_argument("--types", nargs="*"); s.add_argument("--reextract", action="store_true")
    s = sub.add_parser("entities"); s.add_argument("id")
    s = sub.add_parser("show"); s.add_argument("id"); s.add_argument("type")
    s = sub.add_parser("history"); s.add_argument("id"); s.add_argument("type")
    s = sub.add_parser("refine"); s.add_argument("id"); s.add_argument("type"); s.add_argument("instruction")
    s = sub.add_parser("revert"); s.add_argument("id"); s.add_argument("type"); s.add_argument("version", type=int)
    s = sub.add_parser("fetch"); s.add_argument("id"); s.add_argument("--out", default="/out"); s.add_argument("--version", type=int)
    s.add_argument("--type"); s.add_argument("--svg", action="store_true", help="also save SVG")
    s = sub.add_parser("delete"); s.add_argument("id")
    s = sub.add_parser("refine-project", help="refine entities of the whole project"); s.add_argument("id"); s.add_argument("instruction")
    s = sub.add_parser("entities-history"); s.add_argument("id")
    s = sub.add_parser("entities-revert"); s.add_argument("id"); s.add_argument("version", type=int)
    s = sub.add_parser("reattach"); s.add_argument("id"); s.add_argument("type")
    s = sub.add_parser("jobs", help="jobs of a project, newest first"); s.add_argument("id")
    s = sub.add_parser("job"); s.add_argument("job_id")
    s = sub.add_parser("events"); s.add_argument("id"); s.add_argument("--after", type=int, default=0)
    a = ap.parse_args()

    with client() as c:
        if a.cmd == "health":
            r = c.get("/health"); print(json.dumps(r.json(), indent=2)); sys.exit(0 if r.status_code == 200 else 1)
        elif a.cmd == "list":
            for p in check(c.get("/projects")):
                print(f"{p['id']}  {p['status']:10s} {p['name']}")
        elif a.cmd == "create":
            body = {"prompt": a.prompt, "research_md": Path(a.research).read_text(encoding="utf-8"), "name": a.name}
            p = check(c.post("/projects", json=body))
            print(f"created {p['id']}")
            show(wait(c, p["id"]) if not a.no_wait else p)
        elif a.cmd == "status":
            show(wait(c, a.id) if a.wait else check(c.get(f"/projects/{a.id}")))
        elif a.cmd == "regenerate":
            check(c.post(f"/projects/{a.id}/generate", json={"types": a.types, "reextract": a.reextract}))
            show(wait(c, a.id))
        elif a.cmd == "entities":
            print(json.dumps(check(c.get(f"/projects/{a.id}/entities")), ensure_ascii=False, indent=2))
        elif a.cmd == "show":
            print(check(c.get(f"/projects/{a.id}/diagrams/{a.type}"))["mmd"])
        elif a.cmd == "history":
            for r in check(c.get(f"/projects/{a.id}/diagrams/{a.type}/history")):
                note = f" - {r['instruction']}" if r.get("instruction") else ""
                print(f"v{r['version']:<3} {r['kind']:9s} attempts={r['attempts']} {r['created_at']}{note}")
        elif a.cmd == "refine":
            r = check(c.post(f"/projects/{a.id}/diagrams/{a.type}/refine", params={"wait": "true"}, json={"instruction": a.instruction}))
            print(f"new version v{r['version']} (attempts={r['attempts']})")
        elif a.cmd == "revert":
            r = check(c.post(f"/projects/{a.id}/diagrams/{a.type}/revert", json={"version": a.version}))
            print(f"new version v{r['version']} (copy of v{a.version})")
        elif a.cmd == "refine-project":
            r = check(c.post(f"/projects/{a.id}/refine", params={"wait": "true"}, json={"instruction": a.instruction}))
            print(f"entities v{r['entities_version']}{'' if r['changed'] else ' (nothing changed)'}: {r['summary']}")
            print(f"  re-rendered: {', '.join(r['rendered_diagrams']) or '-'}")
            for u in r["unrendered_diagrams"]:
                print(f"  not rendered: {u['diagram']} ({u['reason']}){': ' + u['error'].splitlines()[0] if u.get('error') else ''}")
        elif a.cmd == "entities-history":
            for r in check(c.get(f"/projects/{a.id}/entities/history")):
                note = f" - {r['instruction']}" if r.get("instruction") else ""
                print(f"v{r['version']:<3} parent={r['parent_version']} affects={','.join(r['affected_diagrams'])} {r['created_at']}{note}")
        elif a.cmd == "entities-revert":
            r = check(c.post(f"/projects/{a.id}/entities/revert", params={"wait": "true"}, json={"version": a.version}))
            print(f"entities v{r['entities_version']} (copy of v{r['reverted_to']}); re-rendered: {', '.join(r['rendered_diagrams']) or '-'}")
        elif a.cmd == "reattach":
            st = check(c.post(f"/projects/{a.id}/diagrams/{a.type}/reattach", params={"wait": "true"}))["state"]
            print(f"{a.type}: {st['status']} v{st['current_version']} detached={st['detached']}")
        elif a.cmd == "jobs":
            for j in check(c.get(f"/projects/{a.id}/jobs")):
                print(job_line(j))
        elif a.cmd == "job":
            print(json.dumps(check(c.get(f"/jobs/{a.job_id}")), ensure_ascii=False, indent=2))
        elif a.cmd == "events":
            r = check(c.get(f"/projects/{a.id}/events", params={"after": a.after}))
            for e in r["events"]:
                print(f"#{e['n']:<4} {e['type']:14s} {json.dumps(e['data'], ensure_ascii=False)}")
            print(f"last={r['last']}")
        elif a.cmd == "fetch":
            out = Path(a.out) / a.id; out.mkdir(parents=True, exist_ok=True)
            p = check(c.get(f"/projects/{a.id}"))
            for t, st in p["diagrams"].items():
                if a.type and t != a.type or not st["current_version"]:
                    continue
                q = {"version": a.version} if a.version else {}
                (out / f"{t}.mmd").write_text(check(c.get(f"/projects/{a.id}/diagrams/{t}/mmd", params=q)), encoding="utf-8")
                png = c.get(f"/projects/{a.id}/diagrams/{t}/png", params=q)
                if png.status_code == 200:
                    (out / f"{t}.png").write_bytes(png.content)
                if a.svg:
                    svg = c.get(f"/projects/{a.id}/diagrams/{t}/svg", params=q)
                    if svg.status_code == 200:
                        (out / f"{t}.svg").write_bytes(svg.content)
                print(f"saved {out / t}.(mmd|png{'|svg' if a.svg else ''})")
        elif a.cmd == "delete":
            check(c.delete(f"/projects/{a.id}")); print("deleted")


if __name__ == "__main__":
    main()
