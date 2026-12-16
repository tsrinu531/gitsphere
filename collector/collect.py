"""GitSphere nightly collector.

Builds data/students.json from the newest .xlsx skill-set sheet in data/ (one tab per
year; columns Roll No, Student Name, Department, Passed Out Year, HackerRank Profile,
LeetCode Profile, CodeChef Profile, Codeforces Profile, GitHub Profile, No. of Projects,
Tech Stack), then fetches public profile
statistics from GitHub, LeetCode, CodeChef, Codeforces and HackerRank.
Writes data/platforms.json, which the GitSphere web page reads.

Runs in GitHub Actions (see .github/workflows/collect.yml), or locally:
    GH_TOKEN=ghp_xxx python collector/collect.py
Optional: --only leetcode,codeforces   --limit 20   (for testing)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

import threading
from concurrent.futures import ThreadPoolExecutor

import requests

ROOT = Path(__file__).resolve().parent.parent
STUDENTS = ROOT / "data" / "students.json"
OUT = ROOT / "data" / "platforms.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 GitSphere-collector")
_local = threading.local()


class _S:  # one requests.Session per thread (platforms run in parallel)
    def __getattr__(self, name):
        if not hasattr(_local, "s"):
            _local.s = requests.Session()
            _local.s.headers.update({"User-Agent": UA, "Accept-Language": "en"})
        return getattr(_local.s, name)


S = _S()
NOW = dt.datetime.now(dt.timezone.utc)


_lock = threading.Lock()


def log(*a):
    with _lock:
        print(*a, flush=True)


def get(url, tries=3, **kw):
    for i in range(tries):
        try:
            r = S.get(url, timeout=25, **kw)
            if r.status_code == 429:
                time.sleep(20 * (i + 1)); continue
            return r
        except requests.RequestException:
            time.sleep(3 * (i + 1))
    return None


# ---------------- GitHub (GraphQL, batched) ----------------
GH_Q = """login name url avatarUrl
 repositories(first:30, ownerAffiliations:OWNER, isFork:false, orderBy:{field:PUSHED_AT,direction:DESC}){
   totalCount nodes{ stargazerCount pushedAt primaryLanguage{name} } }
 contributionsCollection{ totalCommitContributions totalPullRequestContributions
   contributionCalendar{ totalContributions weeks{ contributionDays{ date contributionCount } } } }"""


def github(handles):
    tok = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not tok:
        log("  github: no token, skipped"); return {}
    hdr = {"Authorization": f"Bearer {tok}"}
    out, ok = {}, [h for h in handles if re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}", h)]
    for i in range(0, len(ok), 10):
        batch = ok[i:i + 10]
        q = "query{ " + " ".join(f'u{j}: user(login:"{u}"){{ {GH_Q} }}' for j, u in enumerate(batch)) + " }"
        try:
            r = S.post("https://api.github.com/graphql", json={"query": q}, headers=hdr, timeout=40)
            data = (r.json() or {}).get("data") or {}
        except Exception as e:
            log("  github batch error", e); time.sleep(5); continue
        for j, u in enumerate(batch):
            d = data.get(f"u{j}")
            if not d:
                out[u] = {"found": False}; continue
            days = [x for w in d["contributionsCollection"]["contributionCalendar"]["weeks"] for x in w["contributionDays"]]
            active = [x["date"] for x in days if x["contributionCount"] > 0]
            langs = {}
            for n in d["repositories"]["nodes"]:
                if n["primaryLanguage"]:
                    langs[n["primaryLanguage"]["name"]] = langs.get(n["primaryLanguage"]["name"], 0) + 1
            cut90 = (NOW - dt.timedelta(days=90)).date().isoformat()
            out[u] = {"found": True, "login": d["login"], "avatar": d["avatarUrl"],
                      "year_total": d["contributionsCollection"]["contributionCalendar"]["totalContributions"],
                      "commits_year": d["contributionsCollection"]["totalCommitContributions"],
                      "prs_year": d["contributionsCollection"]["totalPullRequestContributions"],
                      "active_days_90": sum(1 for x in days if x["date"] >= cut90 and x["contributionCount"] > 0),
                      "last_active": max(active) if active else None,
                      "daily90": [x["contributionCount"] for x in days if x["date"] >= cut90],
                      "repos": d["repositories"]["totalCount"],
                      "stars": sum(n["stargazerCount"] for n in d["repositories"]["nodes"]),
                      "languages": [k for k, _ in sorted(langs.items(), key=lambda kv: -kv[1])][:4]}
        if i % 250 == 0:
            log(f"  github {min(i + 10, len(ok))}/{len(ok)}")
        time.sleep(0.4)
    return out


# ---------------- LeetCode (GraphQL) ----------------
LC_Q = """query($u:String!){
 matchedUser(username:$u){ username profile{ ranking }
   submitStatsGlobal{ acSubmissionNum{ difficulty count } } }
 userContestRanking(username:$u){ rating attendedContestsCount topPercentage } }"""


def leetcode(handles):
    out = {}
    hdr = {"Content-Type": "application/json", "Referer": "https://leetcode.com", "Origin": "https://leetcode.com"}
    for i, h in enumerate(handles):
        try:
            r = S.post("https://leetcode.com/graphql", json={"query": LC_Q, "variables": {"u": h}}, headers=hdr, timeout=25)
            if r.status_code == 429:
                time.sleep(30); r = S.post("https://leetcode.com/graphql", json={"query": LC_Q, "variables": {"u": h}}, headers=hdr, timeout=25)
            d = r.json().get("data") or {}
            mu = d.get("matchedUser")
            if not mu:
                out[h] = {"found": False}
            else:
                ac = {x["difficulty"]: x["count"] for x in mu["submitStatsGlobal"]["acSubmissionNum"]}
                cr = d.get("userContestRanking") or {}
                out[h] = {"found": True, "solved": ac.get("All", 0), "easy": ac.get("Easy", 0), "medium": ac.get("Medium", 0),
                          "hard": ac.get("Hard", 0), "ranking": (mu.get("profile") or {}).get("ranking"),
                          "rating": round(cr["rating"]) if cr.get("rating") else None,
                          "contests": cr.get("attendedContestsCount") or 0}
        except Exception as e:
            out[h] = {"error": str(e)[:80]}
        if i % 250 == 0:
            log(f"  leetcode {i + 1}/{len(handles)}")
        time.sleep(0.6)
    return out


# ---------------- Codeforces (official API) ----------------
def codeforces(handles):
    out = {}
    for i in range(0, len(handles), 200):
        batch = handles[i:i + 200]
        for _ in range(60):  # a wrong handle fails the whole batch: drop it and retry
            if not batch:
                break
            r = get("https://codeforces.com/api/user.info?checkHistoricHandles=false&handles=" + ";".join(batch))
            try:
                j = r.json()
            except Exception:
                j = {}
            time.sleep(2.1)
            if j.get("status") == "OK":
                for u in j["result"]:
                    out[u["handle"].lower()] = {"found": True, "handle": u["handle"], "rating": u.get("rating"),
                                                "max_rating": u.get("maxRating"), "rank": u.get("rank")}
                break
            m = re.search(r"handle (\S+) not found", j.get("comment", ""))
            if not m:
                log("  codeforces batch failed:", j.get("comment", "no response")); break
            bad = m.group(1).lower()
            out[bad] = {"found": False}
            batch = [h for h in batch if h.lower() != bad]
    # solved problem counts (one call per found user)
    found = [v for v in out.values() if v.get("found")]
    for n, v in enumerate(found):
        r = get(f"https://codeforces.com/api/user.status?handle={v['handle']}&from=1&count=10000")
        try:
            subs = r.json().get("result") or []
            v["solved"] = len({(s["problem"].get("contestId"), s["problem"].get("index"))
                               for s in subs if s.get("verdict") == "OK"})
        except Exception:
            v["solved"] = None
        if n % 250 == 0:
            log(f"  codeforces solved {n + 1}/{len(found)}")
        time.sleep(2.1)
    return {h: out.get(h.lower(), {"found": False}) for h in handles}


# ---------------- CodeChef (public profile page) ----------------
def codechef(handles):
    out = {}
    for i, h in enumerate(handles):
        r = get(f"https://www.codechef.com/users/{h}")
        if r is None:
            out[h] = {"error": "network"}
        elif r.status_code == 404 or "/users/" not in r.url:
            out[h] = {"found": False}
        else:
            t = r.text
            rating = re.search(r'class="rating-number"[^>]*>\s*(\d+)', t)
            stars = re.search(r'(\d)\s*(?:&#9733;|★)', t)
            high = re.search(r'Highest Rating\s*(\d+)', t)
            solved = re.search(r'Total Problems Solved:\s*(\d+)', t)
            contests = re.search(r'No\. of Contests Participated:\s*<b>\s*(\d+)', t)
            if not (rating or solved):
                out[h] = {"found": False}
            else:
                out[h] = {"found": True, "rating": int(rating.group(1)) if rating else None,
                          "stars": int(stars.group(1)) if stars else None,
                          "max_rating": int(high.group(1)) if high else None,
                          "solved": int(solved.group(1)) if solved else None,
                          "contests": int(contests.group(1)) if contests else None}
        if i % 250 == 0:
            log(f"  codechef {i + 1}/{len(handles)}")
        time.sleep(1.2)
    return out


# ---------------- HackerRank (public badges) ----------------
def hackerrank(handles):
    out = {}
    for i, h in enumerate(handles):
        r = get(f"https://www.hackerrank.com/rest/hackers/{h}/badges", headers={"Accept": "application/json"})
        try:
            if r is None:
                raise ValueError("network")
            if r.status_code == 404:
                out[h] = {"found": False}
            else:
                models = r.json().get("models") or []
                badges = [{"name": m.get("badge_name"), "stars": m.get("stars") or 0, "solved": m.get("solved") or 0}
                          for m in models if m.get("badge_name")]
                badges.sort(key=lambda b: (-b["stars"], -b["solved"]))
                out[h] = {"found": True, "badges": badges[:6],
                          "total_stars": sum(b["stars"] for b in badges),
                          "max_stars": max([b["stars"] for b in badges] or [0]),
                          "solved": sum(b["solved"] for b in badges)}
        except Exception as e:
            out[h] = {"error": str(e)[:80]}
        if i % 250 == 0:
            log(f"  hackerrank {i + 1}/{len(handles)}")
        time.sleep(1.0)
    return out


# ---------------- student list from the skill-set spreadsheet ----------------
PAT = {
    "hackerrank": r"hackerrank\.com/(?:profile/)?([A-Za-z0-9_.\-]+)",
    "leetcode": r"leetcode\.com/(?:u/)?([A-Za-z0-9_.\-]+)",
    "codechef": r"codechef\.com/users/([A-Za-z0-9_.\-]+)",
    "codeforces": r"codeforces\.com/profile/([A-Za-z0-9_.\-]+)",
    "github": r"github\.com/([A-Za-z0-9\-]+)",
}
COLS = {"hackerrank": "HackerRank Profile", "leetcode": "LeetCode Profile", "codechef": "CodeChef Profile",
        "codeforces": "Codeforces Profile", "github": "GitHub Profile"}
BAD = {"na", "nil", "none", "no", "null", "-", "profile", "u", "users", "login", "signup", "accounts", "dashboard", "problemset",
       "settings", "yes", "leaderboard", "contest", "contests", "progress", "problem-list", "problems", "5star", "en", "explore",
       "home", "submissions"}


def _handle(v, plat):
    if v is None:
        return ""
    s = str(v).strip()
    m = re.search(PAT[plat], s, re.I)
    h = m.group(1) if m else ""
    if not m:  # a bare username typed instead of a link
        t = s.lstrip("@")
        if re.fullmatch(r"[A-Za-z0-9_.\-]{3,40}", t) and t.lower() not in BAD:
            h = t
    h = h.strip("/.")
    return "" if (h.lower() in BAD or h.isdigit()) else h


def students_from_xlsx():
    import openpyxl
    files = sorted(list((ROOT / "data").glob("*.xlsx")) + list(ROOT.glob("*.xlsx")), key=lambda f: f.stat().st_mtime)
    if not files:
        return None
    src = files[-1]
    log(f"student list: {src.name}")
    wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
    best = {}
    for ws in wb:
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        ix = {str(h or "").strip(): i for i, h in enumerate(rows[0])}
        if "Roll No" not in ix:
            continue
        val = lambda r, c: r[ix[c]] if c in ix and ix[c] < len(r) else None
        for r in rows[1:]:
            roll = str(val(r, "Roll No") or "").strip().upper()
            name = " ".join(str(val(r, "Student Name") or "").split()).title()
            if not roll and not name:
                continue
            rec = {"year": ws.title.strip(), "roll_no": roll, "name": name, "dept": str(val(r, "Department") or "").strip(),
                   "batch": str(val(r, "Passed Out Year") or "").strip(),
                   "projects": str(val(r, "No. of Projects") or "").strip(),
                   "tech": " ".join(str(val(r, "Tech Stack") or "").replace("**", "").split())[:100]}
            for p, c in COLS.items():
                rec[p] = _handle(val(r, c), p)
            k = roll or name
            n = sum(bool(rec[p]) for p in COLS)
            if k not in best or n > sum(bool(best[k][p]) for p in COLS):
                best[k] = rec
    return list(best.values())


PLATFORMS = {"github": github, "leetcode": leetcode, "codeforces": codeforces, "codechef": codechef, "hackerrank": hackerrank}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="comma-separated platforms")
    ap.add_argument("--limit", type=int, default=0, help="first N students only (testing)")
    a = ap.parse_args()
    built = students_from_xlsx()
    if built:
        STUDENTS.parent.mkdir(parents=True, exist_ok=True)
        STUDENTS.write_text(json.dumps(built, separators=(",", ":")), encoding="utf-8")
        log(f"  {len(built)} students")
    students = json.loads(STUDENTS.read_text(encoding="utf-8"))
    if a.limit:
        students = students[:a.limit]
    prev = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    prev_by_roll = {s["roll_no"]: s for s in prev.get("students", [])}
    only = [p for p in a.only.split(",") if p] or list(PLATFORMS)
    results, status = {}, dict(prev.get("status", {}))

    def run(p):
        handles = sorted({s[p] for s in students if s.get(p)})
        log(f"{p}: {len(handles)} handles")
        t0 = time.time()
        try:
            results[p] = PLATFORMS[p](handles)
            got = sum(1 for v in results[p].values() if v.get("found"))
            status[p] = {"ok": True, "found": got, "handles": len(handles), "at": NOW.isoformat(timespec="minutes"),
                         "seconds": round(time.time() - t0)}
            log(f"  {p}: {got}/{len(handles)} found in {round(time.time() - t0)}s")
        except Exception as e:
            status[p] = {"ok": False, "error": str(e)[:200], "at": NOW.isoformat(timespec="minutes")}
            log(f"  {p} FAILED: {e}")

    with ThreadPoolExecutor(max_workers=len(only)) as ex:
        list(ex.map(run, only))
    rows = []
    for s in students:
        old = prev_by_roll.get(s["roll_no"], {})
        rec = {k: s.get(k, "") for k in ("year", "roll_no", "name", "dept", "batch", "projects", "tech")}
        rec["handles"] = {p: s.get(p, "") for p in PLATFORMS}
        for p in PLATFORMS:
            h = s.get(p)
            new = results.get(p, {}).get(h) if h else None
            # keep yesterday's value when today's fetch failed or the platform was not run
            if new is None or "error" in new:
                new = old.get(p) if old.get("handles", {}).get(p) == h else None
            rec[p] = new
        rows.append(rec)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"generated": NOW.isoformat(timespec="minutes"), "status": status, "students": rows},
                              separators=(",", ":")), encoding="utf-8")
    log(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, {len(rows)} students)")


if __name__ == "__main__":
    sys.exit(main())
