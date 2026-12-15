"""Read an internship posting's text straight from the job site's public data feed.

The scan task's web fetch is blocked by most job sites, so every posting used to score a flat 5 ("Couldn't read the
posting's requirements"). Most applicant-tracking systems publish the same posting as JSON for their own job boards;
this reads that instead, and falls back to the page's schema.org JobPosting data or its plain text.

It also says how each posting is applied to: "cloud" sites take a one-page application with no account (Greenhouse,
Lever, Ashby, SmartRecruiters, Jobvite, JazzHR), "laptop" sites need an account made in Kyran's own browser
(Workday, iCIMS, Oracle, SuccessFactors and the rest), and "link" postings (LinkedIn, Handshake, an email) need
their real application page found first.

  python -m jarvis.postings read URL               one posting, as JSON
  python -m jarvis.postings enrich --jobs DIR      every new job still missing its text: writes details.text
                                                   (trimmed), details.questions and apply ("cloud"/"laptop"/"link")
"""
import argparse
import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}
TEXT_LIMIT = 6000  # enough for requirements; job files stay small
UNREAD = "Couldn't read the posting's requirements."

CLOUD = {"greenhouse", "lever", "ashby", "smartrecruiters", "jobvite", "jazzhr"}
LINK = {"linkedin", "handshake", "gmail", "simplify"}
KINDS = [("greenhouse", r"greenhouse\.io"), ("lever", r"jobs\.lever\.co"), ("ashby", r"ashbyhq\.com"),
         ("workday", r"myworkdayjobs\.com|myworkdaysite\.com"), ("icims", r"icims\.com|[?&]icims=1"),
         ("smartrecruiters", r"smartrecruiters\.com"), ("jobvite", r"jobvite\.com"), ("jazzhr", r"applytojob\.com"),
         ("oracle", r"oraclecloud\.com"), ("successfactors", r"successfactors|ats=successfactors|jobs\.hr\.cloud\.sap"),
         ("taleo", r"taleo\.net"), ("ultipro", r"ultipro\.com|ukg\.net"), ("adp", r"adp\.com"),
         ("linkedin", r"linkedin\.com"), ("handshake", r"joinhandshake\.com"), ("gmail", r"mail\.google\.com"),
         ("simplify", r"simplify\.jobs")]


def kind(url: str) -> str:
    for name, pat in KINDS:
        if re.search(pat, url or "", re.I):
            return name
    return "other"


def apply_mode(url: str) -> str:
    k = kind(url)
    return "cloud" if k in CLOUD else "link" if k in LINK else "laptop"


def plain(markup: str) -> str:
    """HTML (possibly escaped twice, as Greenhouse sends it) to readable text."""
    text = html.unescape(html.unescape(markup or ""))
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr)>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _get(url: str, headers=None, **kw):
    r = requests.get(url, headers=headers or UA, timeout=30, **kw)
    r.raise_for_status()
    return r


def _greenhouse(url):
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)", url) or \
        re.search(r"for=([\w-]+).*token=(\d+)", url)
    if not m:
        return None
    d = _get(f"https://boards-api.greenhouse.io/v1/boards/{m[1]}/jobs/{m[2]}", params={"questions": "true"}).json()
    qs = [{"label": q.get("label"), "required": q.get("required", False)} for q in d.get("questions") or []]
    return {"title": d.get("title"), "location": (d.get("location") or {}).get("name"), "text": plain(d.get("content")),
            "questions": qs}


def _lever(url):
    m = re.search(r"jobs\.lever\.co/([\w.-]+)/([0-9a-f-]{36})", url)
    if not m:
        return None
    d = _get(f"https://api.lever.co/v0/postings/{m[1]}/{m[2]}").json()
    parts = [d.get("descriptionPlain", "")] + [f"{l.get('text')}\n{plain(l.get('content'))}" for l in d.get("lists") or []]
    return {"title": d.get("text"), "location": (d.get("categories") or {}).get("location"),
            "text": "\n".join(p for p in parts if p).strip()}


def _ashby(url):
    m = re.search(r"ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", url)
    if not m:
        return None
    d = _get(f"https://api.ashbyhq.com/posting-api/job-board/{m[1]}", params={"includeCompensation": "true"}).json()
    job = next((j for j in d.get("jobs") or [] if j.get("id") == m[2]), None)
    if not job:
        return None
    pay = (job.get("compensation") or {}).get("compensationTierSummary")
    return {"title": job.get("title"), "location": job.get("location"), "pay": pay,
            "text": job.get("descriptionPlain") or plain(job.get("descriptionHtml"))}


def _workday(url):
    u = urlparse(url)
    tenant = u.netloc.split(".")[0]
    path = [p for p in u.path.split("/") if p]
    if path and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", path[0]):
        path = path[1:]  # language prefix like en-US
    if "job" not in path or len(path) < 3:
        return None
    site, rest = path[0], "/".join(path[path.index("job") + 1:])
    d = _get(f"https://{u.netloc}/wday/cxs/{tenant}/{site}/job/{rest}",
             headers={**UA, "Accept": "application/json"}).json().get("jobPostingInfo") or {}
    return {"title": d.get("title"), "location": d.get("location"), "text": plain(d.get("jobDescription"))}


def _smartrecruiters(url):
    m = re.search(r"smartrecruiters\.com/([\w-]+)/(\d+)", url)
    if not m:
        return None
    d = _get(f"https://api.smartrecruiters.com/v1/companies/{m[1]}/postings/{m[2]}").json()
    secs = (d.get("jobAd") or {}).get("sections") or {}
    text = "\n".join(f"{s.get('title', '')}\n{plain(s.get('text'))}" for s in secs.values() if isinstance(s, dict))
    return {"title": d.get("name"), "location": (d.get("location") or {}).get("fullLocation"), "text": text.strip()}


def _oracle(url):
    m = re.search(r"https://([^/]+)/hcmUI/CandidateExperience/[^/]+/sites/([^/]+)/job/(\d+)", url)
    if not m:
        return None
    d = _get(f"https://{m[1]}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails",
             params={"expand": "all", "onlyData": "true", "finder": f'ById;Id="{m[3]}",siteNumber={m[2]}'},
             headers={**UA, "Accept": "application/json"}).json()
    job = (d.get("items") or [{}])[0]
    text = "\n".join(plain(job.get(k)) for k in ("ExternalDescriptionStr", "ExternalQualificationsStr",
                                                 "ExternalResponsibilitiesStr") if job.get(k))
    return {"title": job.get("Title"), "location": job.get("PrimaryLocation"), "text": text}


def _linkedin(url):
    m = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*?-)?(\d{6,})", url) or \
        re.search(r"currentJobId=(\d{6,})", url)
    if not m:
        return None
    page = _get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m[1]}").text
    body = re.search(r'(?s)<div class="show-more-less-html__markup[^"]*">(.*?)</div>', page)
    title = re.search(r'(?s)<h2[^>]*top-card-layout__title[^>]*>(.*?)</h2>', page)
    out = {"title": plain(title[1]) if title else None, "text": plain(body[1]) if body else ""}
    # An "Apply on company website" posting carries the real application link
    ext = re.search(r'<code id="applyUrl"[^>]*><!--"(.*?)"--></code>', page)
    if ext:
        q = parse_qs(urlparse(html.unescape(ext[1])).query)
        out["apply_url"] = (q.get("url") or [html.unescape(ext[1])])[0]
    return out


def _generic(url):
    page = _get(url).text
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for d in data if isinstance(data, list) else data.get("@graph", [data]):
            if isinstance(d, dict) and d.get("@type") == "JobPosting" and d.get("description"):
                return {"title": d.get("title"), "text": plain(d.get("description"))}
    text = plain(page)
    return {"text": text} if len(text) > 400 else None


READERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby, "workday": _workday,
           "smartrecruiters": _smartrecruiters, "linkedin": _linkedin, "oracle": _oracle}


def read(url: str) -> dict:
    """{kind, apply, text, title?, location?, pay?, questions?, apply_url?}; text is "" if nothing could be read."""
    k = kind(url)
    out = {"kind": k, "apply": apply_mode(url), "text": ""}
    for reader in (READERS.get(k), _generic if k not in LINK else None):
        if not reader:
            continue
        try:
            got = reader(url)
        except (requests.RequestException, ValueError, KeyError):
            got = None
        if got and got.get("text"):
            out.update({key: v for key, v in got.items() if v})
            break
    if out.get("apply_url") and apply_mode(out["apply_url"]) != "link":
        out["apply"] = apply_mode(out["apply_url"])  # a LinkedIn posting that links to Greenhouse, say
    out["text"] = out["text"][:TEXT_LIMIT]
    return out


def cover_letter(post: dict) -> str | None:
    """'required' if the form demands one, 'optional' if it asks for one, 'mentioned' if only the text does."""
    asks = [q for q in post.get("questions") or [] if re.search(r"cover letter", q.get("label") or "", re.I)]
    if asks:
        return "required" if any(q.get("required") for q in asks) else "optional"
    if re.search(r"cover letter", post.get("text") or "", re.I):
        return "mentioned"
    return None


def needs_text(job: dict) -> bool:
    return job.get("status", "new") == "new" and not (job.get("details") or {}).get("text") and \
        (job.get("fit") or {}).get("why", UNREAD) == UNREAD


def enrich(folder: Path, limit: int = 40) -> list[str]:
    """Fill details.text, details.questions and apply for new jobs that lack them; returns the ids changed."""
    changed = []
    for f in sorted(Path(folder).glob("*.json")):
        raw = json.loads(f.read_text(encoding="utf-8"))
        job = raw.get("data", raw)
        if not needs_text(job) or len(changed) >= limit:
            continue
        got = read(job.get("url", ""))
        details = dict(job.get("details") or {})
        for key in ("text", "questions", "pay", "location"):
            if got.get(key) and not details.get(key):
                details[key] = got[key]
        letter = cover_letter(got)
        if letter:
            details["coverLetter"] = letter
        job["details"] = details
        job["apply"] = got["apply"]
        job["ats"] = got["kind"]
        if got.get("apply_url"):
            job["applyUrl"] = got["apply_url"]
        f.write_text(json.dumps(raw, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        changed.append(f.stem)
    return changed


def main(argv: list[str]) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["read", "enrich"])
    ap.add_argument("url", nargs="?")
    ap.add_argument("--jobs", type=Path)
    ap.add_argument("--limit", type=int, default=40)
    a = ap.parse_args(argv)
    if a.command == "read":
        json.dump(read(a.url), sys.stdout, ensure_ascii=False, indent=1)
    else:
        if not a.jobs:
            ap.error("enrich needs --jobs DIR")
        json.dump(enrich(a.jobs, a.limit), sys.stdout)


if __name__ == "__main__":
    main(sys.argv[1:])
