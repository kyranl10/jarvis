"""The deterministic half of the internship scan, run by Kyran's scheduled Claude tasks.

The tasks keep the judgment calls (reading postings, rating hire odds, application replies); this does the rest.

  python -m jarvis.internships scan --jobs DIR [--since EPOCH_S] [--top N]
      New candidates from Simplify's Summer 2027 list and the UNC board (data/unc.json), as JSON,
      best first: not already in DIR, no same company-and-title duplicates, within the one-week rule.
  python -m jarvis.internships prune --jobs DIR
      Ids of stale jobs to delete: status new or denied, more than 7 days old by posting date (or added).
  python -m jarvis.internships digest --jobs DIR --day YYYY-MM-DD [--max N] [--min-fit N]
      Today's numbered picks, best odds first: new jobs with a real fit score, numbered 1..N once per day (the
      numbers stick, so "submit 2, 5" means the same jobs all day). Writes pick {day, n} into each picked job file
      and prints {day, picks, letters, text}: letters are good matches that require a cover letter (listed, never
      applied to automatically) and text is the email/thread version.
  python -m jarvis.internships hud --jobs DIR --matched N INTERN_JSON [JOBS_JSON]
      The public jarvis-hud files: this week's postings with their odds scores, never statuses, replies,
      application counts or the reasoning behind a score (the private site reads those from the store). Next to
      JOBS_JSON it also writes jobs.enc: the statuses, replies and older acted-on jobs, encrypted with
      the mail key. The refresh decrypts it and sends it through the private ntfy "-jobs" topic, so the
      internships page shows everything only when opened from Kyran's HUD link.

DIR holds one JSON file per job (ArtifactData list with out_dir); a file is the job, or {"data": job}.
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

SIMPLIFY = "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json"
UNC = Path(__file__).resolve().parent.parent / "data" / "unc.json"
DAY_MS = 864e5
MAX_AGE_DAYS = 7  # Kyran's one-week rule (Oct 14)

# Filters (Kyran's answers, Oct 14; sports boost dropped Dec 15): summer 2027 plus co-ops, all data roles, US plus remote, bachelor's-eligible
TERMS = {"Summer 2027", "Fall 2027", "Spring 2027", "Winter 2027", "Spring 2028"}
US = re.compile(r", (A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]"
                r"|W[AIVY])\b|\bRemote\b|United States|\bUSA?\b", re.I)
DATA = re.compile(r"data|analyt|machine learning|\bML\b|\bAI\b|quant|statist|insight|business intel|decision science", re.I)
SCORES = [(r"data scien", 6), (r"data analy", 5), (r"analytics", 4), (r"business intel|insight", 3),
          (r"statist", 3), (r"machine learning|\bML\b", 2), (r"\bAI\b", 1), (r"quant", 1),
          (r"research", -1), (r"engineer", -2), (r"hardware|firmware|embedded", -4)]

STATUS_GROUPS = {"new": ["new"], "progress": ["tailoring", "review", "ready", "queued", "held"],
                 "applied": ["applied", "interview", "offer", "rejected"], "interview": ["interview", "offer"],
                 "denied": ["denied"]}
PUBLIC_FIELDS = ("id", "company", "title", "url", "posted", "source", "terms", "locations", "details", "added",
                 "sheetAdded")  # plus the fit score alone; fit["why"] stays private


def load_jobs(folder: Path) -> list[dict]:
    jobs = []
    for f in sorted(Path(folder).rglob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        d = d.get("data", d)
        d["id"] = f.stem
        jobs.append(d)
    return jobs


def score(title: str, terms: list[str], locations: list[str]) -> int:
    s = sum(w for pat, w in SCORES if re.search(pat, title, re.I))
    if "Summer 2027" in terms:
        s += 2
    if any(re.search(r", NC\b", l) for l in locations):
        s += 2
    return s


def from_simplify(listings: list[dict], since_s: int = 0) -> list[dict]:
    out = []
    for x in listings:
        if not (x.get("active") and x.get("is_visible")) or x.get("date_posted", 0) < since_s:
            continue
        terms = [t for t in (x.get("terms") or []) if t in TERMS]
        if not terms or not any(US.search(l) for l in x.get("locations") or []):
            continue
        if not DATA.search(x["title"]) and x.get("category") != "Data Science, AI & Machine Learning":
            continue
        degrees = x.get("degrees") or []
        if degrees and "Bachelor's" not in degrees:
            continue
        locations = [l for l in x["locations"] if US.search(l)][:4]
        out.append({"id": x["id"], "company": x["company_name"], "title": x["title"], "url": x["url"],
                    "locations": locations, "terms": terms, "posted": x["date_posted"] * 1000,
                    "category": x.get("category", ""), "sponsorship": x.get("sponsorship", ""), "source": "Simplify",
                    "score": score(x["title"], terms, locations)})
    return out


def from_unc(board: dict) -> list[dict]:
    return [{**r, "terms": [t for t in TERMS if t.lower() in r["title"].lower()] or ["Summer 2027"],
             "score": score(r["title"], ["Summer 2027"], r.get("locations", []))} for r in board.get("rows", [])]


NOISE = {"intern", "interns", "internship", "internships", "summer", "fall", "spring", "winter", "co", "op", "position",
         "type", "start", "the", "and", "of", "for", "inc", "llc", "corp", "us", "usa", "remote", "hybrid"}
STATES = {"al", "ak", "az", "ar", "ca", "co", "ct", "de", "dc", "fl", "ga", "hi", "id", "il", "in", "ia", "ks", "ky", "la",
          "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or",
          "pa", "ri", "sc", "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy", "alabama", "alaska", "arizona",
          "california", "colorado", "florida", "georgia", "illinois", "indiana", "massachusetts", "michigan", "minnesota",
          "missouri", "jersey", "york", "carolina", "ohio", "oregon", "pennsylvania", "tennessee", "texas", "utah",
          "virginia", "washington", "wisconsin"}


def _company(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in NOISE]


def same_company(a: str, b: str) -> bool:
    """'MasterCard' = 'Mastercard'; 'Federal Reserve System' = 'Federal Reserve Bank of Dallas' (first two words)."""
    x, y = _company(a), _company(b)
    if not x or not y:
        return False
    return x == y or " ".join(x) in " ".join(y) or " ".join(y) in " ".join(x) or (len(x) > 1 and x[:2] == y[:2])


def title_words(title: str, company: str = "") -> set[str]:
    """A title's meaningful words, cut to 5 letters so analyst/analytics match, without years, seasons, places or
    the company's own name."""
    text = re.sub(r"artificial intelligence", "ai", title.lower())
    skip = NOISE | STATES | set(_company(company))
    return {w[:5] for w in re.findall(r"[a-z0-9]+", text) if w not in skip and not re.fullmatch(r"20\d\d", w)}


def same_job(a: dict, b: dict) -> bool:
    """The same posting under different spellings: same company, and one title's words contain the other's."""
    if not same_company(a.get("company", ""), b.get("company", "")):
        return False
    x, y = title_words(a.get("title", ""), a.get("company", "")), title_words(b.get("title", ""), b.get("company", ""))
    return x == y or (len(min(x, y, key=len)) >= 2 and (x <= y or y <= x))


def candidates(found: list[dict], known: list[dict], now_ms: int, min_score: int | None = 1) -> list[dict]:
    """New, unduplicated candidates inside the one-week rule, best first; min_score None keeps any score."""
    ids = {j["id"] for j in known}
    seen = list(known)
    out = []
    for j in sorted(found, key=lambda j: (-j["score"], -j.get("posted", 0))):
        if j["id"] in ids or (min_score is not None and j["score"] < min_score):
            continue
        if j.get("posted") and now_ms - j["posted"] > MAX_AGE_DAYS * DAY_MS:
            continue
        if any(same_job(j, k) for k in seen):
            continue
        ids.add(j["id"])
        seen.append(j)
        out.append(j)
    return out


def stale(jobs: list[dict], now_ms: int) -> list[str]:
    """Jobs never acted on (new) or turned down (denied) that are older than the one-week rule."""
    return [j["id"] for j in jobs if j.get("status", "new") in ("new", "denied")
            and (j.get("posted") or j.get("added") or now_ms) < now_ms - MAX_AGE_DAYS * DAY_MS]


def hud_files(jobs: list[dict], matched: int, now_ms: int) -> tuple[dict, dict, dict]:
    """(intern.json, jobs.json, private): the public HUD files say nothing about applications: no statuses,
    replies, application counts or odds reasoning. Private carries each acted-on job's status and reply, the
    counts and recent reply kinds, and the cards of acted-on jobs too old for the public list."""
    counts = {k: sum(j.get("status") in v for j in jobs) for k, v in STATUS_GROUPS.items()}
    fresh, seen = [], set()
    for j in sorted((j for j in jobs if j.get("status") == "new"), key=lambda j: -j.get("posted", 0)):
        if (j.get("fit") or {}).get("score", 0) >= 6 and j["company"] not in seen and len(fresh) < 3:
            seen.add(j["company"])
            fresh.append(j)
    # Replies from the last 3 days: only what kind of reply and when (private only)
    news = sorted((j for j in jobs if (j.get("news") or {}).get("at", 0) > now_ms - 3 * DAY_MS),
                  key=lambda j: -j["news"]["at"])[:3]
    # Public: every new job, plus acted-on ones from this week, all without status, so nothing tells them apart
    recent = lambda j: (j.get("posted") or j.get("added") or 0) >= now_ms - MAX_AGE_DAYS * DAY_MS
    shown = [j for j in jobs if j.get("status", "new") == "new" or recent(j)]
    public = lambda j: {**{k: j[k] for k in PUBLIC_FIELDS if k in j},
                        **({"fit": {"score": j["fit"]["score"]}} if "score" in (j.get("fit") or {}) else {})}
    listing = sorted((public(j) for j in shown), key=lambda j: -j.get("posted", 0))
    intern = {"updated": now_ms, "matched": matched, "listed": len(listing),
              "fresh": [{"company": j["company"], "title": j["title"], "posted": j.get("posted")} for j in fresh]}
    acted = [j for j in jobs if j.get("status", "new") != "new"]
    private = {"updated": now_ms, "counts": counts,
               "news": [{"s": j.get("status"), "a": j["news"]["at"]} for j in news],
               "status": {j["id"]: {"s": j["status"], **({"n": j["news"]["text"], "a": j["news"]["at"]} if j.get("news") else {})}
                          for j in acted},
               "cards": [{k: j[k] for k in ("id", "company", "title", "url", "posted", "source") if k in j}
                         for j in acted if not recent(j)]}
    return intern, {"updated": now_ms, "matched": matched, "jobs": listing}, private


UNREAD = "Couldn't read the posting's requirements."
HOW = {"cloud": "cloud", "laptop": "laptop", "link": "find link"}


def digest(jobs: list[dict], day: str, max_picks: int = 15, min_fit: int = 6) -> dict:
    """The day's numbered picks. Only status-new jobs whose fit was rated from the posting itself; a job picked
    earlier the same day keeps its number. Jobs needing a cover letter go to `letters` instead of the picks."""
    fit = lambda j: (j.get("fit") or {}).get("score", 0)
    rated = [j for j in jobs if j.get("status", "new") == "new" and fit(j) >= min_fit
             and (j.get("fit") or {}).get("why") != UNREAD]
    letters = [j for j in rated if (j.get("details") or {}).get("coverLetter") == "required"]
    pool = [j for j in rated if j not in letters]
    kept = sorted((j for j in pool if (j.get("pick") or {}).get("day") == day), key=lambda j: j["pick"]["n"])
    rest = sorted((j for j in pool if j not in kept), key=lambda j: (-fit(j), -j.get("posted", 0)))
    # Continue after the highest number given today to any job (approved ones included), so a number is never reused.
    picks = list(kept)
    n = max(((j.get("pick") or {}).get("n", 0) for j in jobs if (j.get("pick") or {}).get("day") == day), default=0)
    for j in rest:
        if len(picks) >= max_picks:
            break
        n += 1
        j["pick"] = {"day": day, "n": n}
        picks.append(j)
    card = lambda j: {"n": j.get("pick", {}).get("n"), "id": j["id"], "company": j.get("company"), "title": j.get("title"),
                      "location": ", ".join(j.get("locations") or []) or (j.get("details") or {}).get("location"),
                      "pay": (j.get("details") or {}).get("pay"), "fit": fit(j), "why": (j.get("fit") or {}).get("why"),
                      "apply": j.get("apply", "laptop"), "url": j.get("applyUrl") or j.get("url")}
    out = {"day": day, "picks": [card(j) for j in picks], "letters": [card(j) for j in letters[:5]]}
    lines = [f"Jarvis internship picks for {day}: {len(picks)} to approve."]
    for c in out["picks"]:
        extra = " · ".join(x for x in (c["location"], c["pay"]) if x)
        lines.append(f"{c['n']}. {c['company']}: {c['title']} (odds {c['fit']}/10, {HOW.get(c['apply'], c['apply'])})"
                     + (f"\n   {extra}" if extra else "") + (f"\n   {c['why']}" if c["why"] else "") + f"\n   {c['url']}")
    if out["letters"]:
        lines.append("\nGood matches that require a cover letter (not applied automatically; say which to draft):")
        lines += [f"- {c['company']}: {c['title']} (odds {c['fit']}/10) {c['url']}" for c in out["letters"]]
    lines.append('\nReply to this email (or in the Jarvis thread) with the numbers to submit, like "submit 1, 3, 4", '
                 '"submit all" or "skip 2". '
                 "Approving one means I fill it with your saved answers and check its required terms and privacy "
                 "boxes; anything new I stop and ask about.")
    out["text"] = "\n".join(lines)
    return out


def _fetch_json(url: str):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)


def main(argv: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["scan", "prune", "hud", "digest"])
    ap.add_argument("--day", help="digest: the date the numbers belong to, YYYY-MM-DD")
    ap.add_argument("--max", type=int, default=15, help="digest: at most this many picks")
    ap.add_argument("--min-fit", type=int, default=6, help="digest: lowest odds score to include")
    ap.add_argument("--jobs", type=Path, required=True, help="folder of job JSON files")
    ap.add_argument("--since", type=int, default=0, help="scan: Simplify listings posted after this (unix seconds)")
    ap.add_argument("--top", type=int, default=0, help="scan: at most this many from Simplify")
    ap.add_argument("--matched", type=int, default=0, help="hud: the running match count")
    ap.add_argument("out", nargs="*", type=Path, help="hud: INTERN_JSON [JOBS_JSON]")
    a = ap.parse_args(argv)
    now = int(time.time() * 1000)
    jobs = load_jobs(a.jobs)
    if a.command == "scan":
        simplify = candidates(from_simplify(_fetch_json(SIMPLIFY), a.since), jobs, now)[: a.top or None]
        board = json.loads(UNC.read_text(encoding="utf-8")) if UNC.exists() else {}
        unc = candidates(from_unc(board), jobs + simplify, now, min_score=None)  # the board is already filtered
        json.dump({"unc_newest_added": board.get("newest_added"), "jobs": simplify + unc}, sys.stdout,
                  ensure_ascii=False, indent=1)
    elif a.command == "digest":
        out = digest(jobs, a.day or time.strftime("%Y-%m-%d"), a.max, a.min_fit)
        picked = {c["id"] for c in out["picks"]}
        for j in jobs:
            if j["id"] in picked:
                f = a.jobs / f"{j['id']}.json"
                raw = json.loads(f.read_text(encoding="utf-8"))
                (raw.get("data", raw))["pick"] = j["pick"]
                f.write_text(json.dumps(raw, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        json.dump(out, sys.stdout, ensure_ascii=False, indent=1)
    elif a.command == "prune":
        json.dump(stale(jobs, now), sys.stdout)
    else:
        if not a.out:
            ap.error("hud needs INTERN_JSON [JOBS_JSON]")
        intern, listing, private = hud_files(jobs, a.matched, now)
        a.out[0].write_text(json.dumps(intern, indent=1) + "\n")
        if len(a.out) > 1:
            a.out[1].write_text(json.dumps(listing, separators=(",", ":")) + "\n")
            from . import mailstore
            if mailstore.key():
                mailstore.seal(private, a.out[1].with_name("jobs.enc"))
            else:
                print("No mail key found, so jobs.enc (statuses for the private view) wasn't written.", file=sys.stderr)
        print(json.dumps(intern))


if __name__ == "__main__":
    main(sys.argv[1:])
