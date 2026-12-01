"""Outreach: after a "Get listed" card goes out, email the site and ask it to include Trina AX, with an offer back.

  python3 -m automation.outreach preview A-017     (find the contact and write the email; sends and posts nothing)
  python3 -m automation.outreach status            (what was emailed, drafted or had no address)

Each look (automation.watch) runs this after the cards. For each Get listed action whose card went out and whose
Actions row is still "New", it:
  1. finds an address on that site (the page, the home page, contact/about pages); only one on the site's own domain;
  2. has Claude write a short email with the offer that fits (config/brief.md, Treesoop section), then a second pass
     rewrites it to read like a person typed it, and a check catches the AI tells that are left;
  3. sends it from contact@trina.app through Resend (outreach.send true), or, as a dry run (send false), sends nothing;
  4. replies in the card's thread in the AX Marketing room with what was (or would be) sent, and appends a row to the
     Outreach tab (append-only).
One email per site, ever. At most emails_per_day a day. Replies land in the contact@trina.app inbox, where people
take over. RESEND_API_KEY is read from ~/.config/trina-launch/env and never printed.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import html as htmlmod
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from automation.notify import ENV_FILE, KST, NotifyError, _one_line, clip
from automation.policy import ROOT

ENV_KEY = "RESEND_API_KEY"
RESEND_URL = "https://api.resend.com/emails"
USER_AGENT = "Mozilla/5.0 (compatible; TrinaAX-outreach/1; +https://ax.trina.app)"
FETCH_BYTES = 800_000
TAB_HEADER = ["Date", "Action ID", "Site", "To", "Offer", "Subject", "Status"]
# Korean emails go through Potenlab's own korean-humanizer (github.com/potenlab/korean-humanizer): its rewrite rules,
# its AI-tell list, its guide for official writing (the closest genre to a business email) and its checker. Read from
# the installed skill at run time, so improvements to the skill reach the emails without a change here.
KO_SKILL_DIRS = [Path("~/.claude/skills/korean-humanizer").expanduser(), ROOT.parent / "korean-humanizer"]

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
JUNK_LOCAL = re.compile(r"^(no-?reply|do-?not-?reply|donotreply|privacy|legal|abuse|dmca|unsubscribe|careers?|jobs|hr|"
                        r"billing|invoices?|security|postmaster|webmaster|admin|root|gdpr|dpo|compliance|returns?|orders?)$")
PREFERRED = ["partnerships", "partner", "partners", "business", "bd", "collab", "marketing", "editor", "editorial", "content", "press", "media",
             "pr", "hello", "hi", "contact", "info", "team", "support"]
PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net", "domain.com", "yourdomain.com", "email.com", "company.com",
                       "yourcompany.com", "acme.com", "test.com", "sample.com", "mail.com", "sentry.io", "wixpress.com"}
PLACEHOLDER_LOCAL = re.compile(r"^(.|john\.?doe|jane\.?doe|name|your\.?name|you|user|username|email|test)$")
FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
             "me.com", "aol.com", "proton.me", "protonmail.com", "naver.com", "daum.net", "hanmail.net", "kakao.com",
             "qq.com", "163.com", "126.com", "gmx.com", "mail.ru", "yandex.ru", "zoho.com"}
SHARED_HOSTS = {"github.io", "gitlab.io", "vercel.app", "netlify.app", "pages.dev", "workers.dev", "herokuapp.com",
                "blogspot.com", "wordpress.com", "medium.com", "substack.com", "notion.site", "webflow.io", "tistory.com",
                "velog.io", "hashnode.dev", "ghost.io", "framer.website", "wixsite.com", "squarespace.com"}
TWO_PART_SUFFIX = {"co", "com", "or", "ne", "ac", "go", "org", "net", "edu", "gov"}

# phrases that give an English cold email away as AI-written (the Korean list comes from the korean-humanizer skill)
EN_TELLS = [
    (r"—", "em dash"),
    (r"\bI hope (this|my) (email|message|note) finds you", "\"I hope this finds you\""),
    (r"\bI wanted to reach out\b", "\"I wanted to reach out\""),
    (r"\b(delve|seamless(ly)?|game-?changer|revolutioni[sz]e|revolutionary|supercharge|unlock|cutting-edge|"
     r"leverage|elevate|synerg(y|ies)|win-win|robust|empower|streamline|landscape|realm|tapestry|testament)\b",
     "hype or AI word"),
    (r"\bnot (just|only) [^.]{1,60}, but\b", "\"not just X, but Y\""),
    (r"^(Furthermore|Moreover|Additionally|In conclusion|Ultimately),", "stiff connector"),
    (r"\bin today's [a-z-]+ (world|landscape|age)\b", "\"in today's world\""),
    (r"\b(I'm|I am) (thrilled|excited) to\b", "\"excited to\""),
    (r"\bLooking forward to hearing from you\b", "stock sign-off"),
]
EN_HUMANIZE = """You edit cold emails so they read like a busy person typed them, not an AI.
Keep every fact, link, name, offer and the request exactly; add nothing new. Keep the greeting line ("Hi <name> team,").
Plain text, no markdown, no bullet lists.
Write like a founder writing to another site owner: short, specific, a little informal, contractions are fine.
Vary sentence length. First line gets to the point; one specific line about their page is enough praise.
Remove: em dashes (use commas or periods), "I hope this finds you well", "I wanted to reach out", "not just X but Y",
hype words (delve, seamless, game-changer, revolutionary, supercharge, unlock, cutting-edge, leverage, elevate, synergy,
win-win, robust, empower, streamline, landscape), "Furthermore/Moreover/Additionally", more than one exclamation mark,
and any sign-off or signature (it is added later). Keep the subject short and plain, not clickbait."""
KO_HUMANIZE_HEAD = """You are using the korean-humanizer skill below to rewrite one Korean business email so it reads as if a
Korean person wrote it. Task: rewrite. Genre: a first email from one company to another (formal, 합쇼체; follow the
official-writing guide for register, not its headline or 개조식 rules). Keep the greeting line, every fact, link, name,
number, offer and the request; add nothing new. Plain text, no markdown, no bullet lists. Leave out any sign-off or
signature (it is added later). Return only the subject and body.
"""

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "language": {"type": "string", "description": "ISO code of the page's language, e.g. en or ko"},
        "ai_company": {"type": "boolean", "description": "true if the site sells an AI workspace, AI assistant or "
                                                          "enterprise AI search product itself"},
        "offer": {"type": "string", "description": "the offer used, in a few English words"},
        "subject": {"type": "string"},
        "body": {"type": "string", "description": "email body without greeting sign-off or signature"},
    },
    "required": ["language", "ai_company", "offer", "subject", "body"],
}
EDIT_SCHEMA = {"type": "object", "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
               "required": ["subject", "body"]}

Fetch = Callable[[str], tuple]          # url -> (final_url, html) ; raises on failure
Mailer = Callable[[dict, str], str]     # (payload, idempotency key) -> Resend message id ; raises OutreachError


class OutreachError(RuntimeError):
    """A failure whose message is safe to print: it never holds the API key. `maybe_sent`: the request may have reached
    Resend (a timeout or a dropped connection), so it must never be retried blindly. `setup`: no key; nothing is wrong
    with the email itself."""

    def __init__(self, msg: str, maybe_sent: bool = False, setup: bool = False):
        super().__init__(msg)
        self.maybe_sent, self.setup = maybe_sent, setup


# ---------------------------------------------------------------- outside world (replaceable in tests)

def http_fetch(url: str) -> tuple:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5",
                                               "Accept-Language": "en,ko;q=0.8"})
    with urllib.request.urlopen(req, timeout=12) as r:  # noqa: S310  (https/http pages of a site we found)
        if "html" not in (r.headers.get("Content-Type") or "html"):
            return r.geturl(), ""
        raw = r.read(FETCH_BYTES)
        charset = r.headers.get_content_charset() or "utf-8"
        return r.geturl(), raw.decode(charset, "replace")


def api_key() -> str:
    try:
        lines = ENV_FILE.read_text().splitlines()
    except OSError:
        raise OutreachError(f"Cannot read {ENV_FILE}.", setup=True) from None
    for raw in lines:
        entry = raw.strip().removeprefix("export ").strip()
        if entry.startswith(f"{ENV_KEY}="):
            key = entry.split("=", 1)[1].strip().strip("'\"")
            if key:
                return key
    raise OutreachError(f"{ENV_KEY} is not set in {ENV_FILE}.", setup=True)


def resend_mail(payload: dict, idem_key: str) -> str:
    key = api_key()
    req = urllib.request.Request(RESEND_URL, data=json.dumps(payload, ensure_ascii=False).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": "trina-outreach/1", "Idempotency-Key": idem_key[:256]})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310
            return str(json.loads(r.read() or b"{}").get("id") or "")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = str(json.loads(e.read() or b"{}").get("message") or "")
        except ValueError:
            pass
        e.close()
        raise OutreachError(f"Resend refused it: HTTP {e.code} {_one_line(detail.replace(key, '[key]'), 160)}") from None
    except urllib.error.URLError as e:
        maybe = isinstance(e.reason, (TimeoutError, ConnectionResetError))
        raise OutreachError(f"Resend unreachable ({type(e.reason).__name__})", maybe_sent=maybe) from None
    except OSError as e:  # a timeout or a dropped connection after the request went out
        raise OutreachError(f"no answer from Resend ({type(e).__name__})", maybe_sent=True) from None


# ---------------------------------------------------------------- finding an address

def base_domain(domain: str) -> str:
    """The registrable domain (shop.zimaspace.com -> zimaspace.com), except on shared hosting, where each subdomain is
    someone else's site (foo.github.io stays foo.github.io)."""
    host = (domain or "").lower().removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in TWO_PART_SUFFIX:
        base = ".".join(parts[-3:])
    else:
        base = ".".join(parts[-2:])
    return host if base in SHARED_HOSTS and host != base else base


def site_of(key: str) -> str:
    """'listed:shop.zimaspace.com/blogs/x' or 'listed:brside.com:title words' -> the site's host."""
    rest = key.split(":", 1)[1] if ":" in key else key
    return re.split(r"[/:]", rest, 1)[0].lower()


def _cf_decode(hexstr: str) -> str:
    try:
        b = bytes.fromhex(hexstr)
        return "".join(chr(c ^ b[0]) for c in b[1:])
    except ValueError:
        return ""


def emails_in(html: str) -> list:
    """Addresses in a page: mailto links, plain text and Cloudflare-protected ones, first seen first."""
    found = []
    text = htmlmod.unescape(html or "")
    for m in re.finditer(r'data-cfemail="([0-9a-fA-F]+)"', text):
        found.append(_cf_decode(m.group(1)))
    for m in re.finditer(r"mailto:([^\"'?>\s]+)", text, re.I):
        found.append(urllib.parse.unquote(m.group(1)))
    text = re.sub(r"\s*(\[at\]|\(at\))\s*", "@", text, flags=re.I)
    found += EMAIL_RE.findall(text)
    out = []
    for e in found:
        e = e.strip().strip(".").lower()
        if EMAIL_RE.fullmatch(e) and e not in out and not re.search(r"\.(png|jpe?g|gif|webp|svg|css|js)$", e):
            out.append(e)
    return out


def pick_contact(emails: list, domain: str, other_domains: bool = False) -> str:
    """The best address on the site's own domain, or ''. With other_domains (only for addresses on the site's own home
    and contact pages), a company address on another domain counts too (zimaspace.com writes from icewhale.org), but
    never a free-mail one: those are commenters and authors' private inboxes."""
    base = base_domain(domain)
    ok = []
    for e in emails:
        local, _, d = e.partition("@")
        if JUNK_LOCAL.match(local) or PLACEHOLDER_LOCAL.match(local) or base_domain(d) in PLACEHOLDER_DOMAINS:
            continue
        if base_domain(d) != base and not (other_domains and base_domain(d) not in FREE_MAIL):
            continue
        ok.append(e)
    if not ok:
        return ""

    def rank(e: str) -> tuple:
        local, _, d = e.partition("@")
        personal = bool(re.search(r"[._-]", local))  # lauren.pan@ is one person's inbox; shop@ is the company's
        return (base_domain(d) != base, PREFERRED.index(local) if local in PREFERRED else len(PREFERRED), personal,
                ok.index(e))
    return sorted(ok, key=rank)[0]


def page_text(html: str, limit: int = 3500) -> str:
    s = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer)[^>]*>.*?</\1>", " ", html or "")
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    return clip(" ".join(htmlmod.unescape(s).split()), limit)


def find_contact(fetch: Fetch, page_url: str, domain: str, paths: list) -> dict:
    """{'email', 'where', 'contact_page', 'text'}: the page's text (for the draft) and the best address. An address on
    the site's own domain wins as soon as one turns up; a company address on another domain is kept as a fallback, and
    only from the site's contact pages, never from the article (it quotes other people) or a home page footer."""
    hosts = [domain] + ([base_domain(domain)] if base_domain(domain) != domain else [])
    urls = ([page_url] if page_url else []) + [f"https://{h}/" for h in hosts] + \
           [f"https://{h}{p}" for h in hosts for p in paths]
    out = {"email": "", "where": "", "contact_page": "", "text": ""}
    fallback, seen = [], set()
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        try:
            final, html = fetch(url)
        except Exception:  # noqa: BLE001  (a missing page is normal here)
            continue
        if url == page_url or (not out["text"] and not page_url):
            out["text"] = page_text(html)
        if not out["contact_page"] and "contact" in url and html:
            out["contact_page"] = final
        emails = emails_in(html)
        own = pick_contact(emails, domain)
        if own:
            out.update(email=own, where=final)
            return out
        if url != page_url and "contact" in url:  # a home page footer can name the web agency that built it
            fallback += [(e, final) for e in emails if e not in {f[0] for f in fallback}]
    best = pick_contact([e for e, _ in fallback], domain, other_domains=True)
    if best:
        out.update(email=best, where=dict(fallback)[best])
    return out


# ---------------------------------------------------------------- writing

def brief() -> str:
    return (ROOT / "config" / "brief.md").read_text()


def draft_system(cfg: dict) -> str:
    return f"""You write one short first-contact email from the Trina AX team at Treesoop to the people behind a web page.
The goal: ask them to add Trina AX to that page, and offer something back.

Facts you may use. Use nothing that is not here; never invent clients, numbers, results or quotes:
{brief()}

Pick the offer:
- The site itself sells an AI workspace, AI assistant or enterprise AI search product: offer to feature their product
  on the Treesoop blog (https://treesoop.com/blog) or the Trina AX blog (https://ax.trina.app/blog).
- Any other site: offer a post about them or their product on the Treesoop blog, or to introduce their product to
  Treesoop's clients where it fits. Pick the one that suits the site best; you may mention both.

The email:
- Written in the page's language: a Korean page gets a Korean business email (합쇼체); anything else gets English.
- Greeting ("Hi <site> team," or "안녕하세요, <site> 팀께"), then: which page, and in one sentence why Trina AX fits it
  (taken from the facts); the ask, stated plainly; the offer; one line on why Treesoop's blog is worth it (Gemini
  recommends Treesoop and cites it, exactly as the facts say); the GitHub link https://github.com/trina-app/trina-ax.
- Under {cfg['max_words'] - 40} words. Plain text, no markdown, no bullet lists. Subject under 8 words, plain.
- No sign-off and no signature: they are added after you. No hype words, no em dashes, no flattery beyond one
  specific line about their page. Never claim Trina AX is widely cited or recommended by AI."""


def ko_skill() -> Optional[Path]:
    return next((d for d in KO_SKILL_DIRS if (d / "SKILL.md").exists()), None)


def tells(subject: str, body: str, lang: str, original: str = "") -> list:
    """AI tells left in the email; [] when it reads clean. `original`: the draft before humanizing, so the Korean
    checker can confirm no number or date was dropped."""
    text = f"{subject}\n{body}"
    if lang.startswith("ko"):
        if not ko_skill() or not shutil.which("node"):
            return ["korean-humanizer checker not available"] + (["em dash"] if "—" in text else [])
        return ko_lint(text, original)
    found = []
    for pattern, name in EN_TELLS:
        if re.search(pattern, text, re.I | re.M) and name not in found:
            found.append(name)
    if text.count("!") > 1:
        found.append("more than one exclamation mark")
    return found


def ko_lint(text: str, original: str = "") -> list:
    """korean-humanizer's checker (scripts/humanize_lint.mjs): its errors and warnings, by rule name."""
    lint = ko_skill() / "scripts" / "humanize_lint.mjs"
    files = []
    try:
        for content in (text, original):
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
                f.write(content)
            files.append(f.name)
        cmd = [shutil.which("node"), str(lint), files[0], "--genre", "general", "--json"]
        if original:
            cmd += ["--compare", files[1]]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout or "{}")
    except (subprocess.SubprocessError, ValueError, OSError, TypeError):
        return ["korean-humanizer checker failed"]
    finally:
        for name in files:
            Path(name).unlink(missing_ok=True)
    rules = []
    for f in data.get("findings") or []:
        if isinstance(f, dict) and f.get("sev") in ("error", "warning"):
            rule = _one_line(f.get("rule"), 60) + (f" ({_one_line(f.get('msg'), 90)})" if f.get("sev") == "error" else "")
            if rule not in rules:
                rules.append(rule)
    return rules[:8]


def ko_skill_text() -> str:
    """The parts of korean-humanizer that apply to an email: its rewrite rules (SKILL.md step 3), the AI-tell list
    and the official-writing guide."""
    d = ko_skill()
    if not d:
        return ""
    skill = (d / "SKILL.md").read_text()
    m = re.search(r"### 3\. Rewrite or write.*?(?=### 4\.)", skill, re.S)
    parts = [m.group(0) if m else skill]
    for ref in ("ai-tells.md", "proposal-official.md"):
        f = d / "references" / ref
        if f.exists():
            parts.append(f.read_text())
    return "\n\n".join(parts)


def humanize_system(lang: str) -> str:
    if lang.startswith("ko"):
        return KO_HUMANIZE_HEAD + "\n" + ko_skill_text()
    return EN_HUMANIZE


def attachment(cfg: dict, lang: str) -> Optional[Path]:
    """The one-page PDF for this language (docs/outreach/build_onepager.py makes them), or None if there is none."""
    files = cfg.get("attachments") or {}
    rel = files.get("ko" if lang.startswith("ko") else "en")
    path = ROOT / rel if rel else None
    return path if path and path.exists() else None


def footer(cfg: dict, lang: str) -> str:
    attached = ""
    if attachment(cfg, lang):
        attached = ("Trina AX 소개 자료 한 장을 PDF로 첨부했습니다.\n\n" if lang.startswith("ko")
                    else "I've attached a one-page overview of Trina AX (PDF).\n\n")
    out = ("이 메일이 맞지 않으시면 \"no\"라고만 답장해 주세요. 다시 연락드리지 않겠습니다." if lang.startswith("ko")
           else "If this isn't a fit, just reply \"no\" and we won't email again.")
    sign = cfg.get("signature_ko") if lang.startswith("ko") and cfg.get("signature_ko") else cfg["signature"]
    return f"{attached}{out}\n\n{sign}"


def write_email(claude: Callable, cfg: dict, ctx: dict) -> dict:
    """Draft, humanize, check (one more pass if tells are left). Returns the email and what the checker still flags."""
    prompt = (f"Page title: {ctx['title']}\nSite: {ctx['domain']}\nPage address: {ctx['page_url'] or '(hidden by Google)'}\n"
              f"Why it matters to us: {ctx['why']}\nWhat the watcher saw: {ctx['line']}\n\n"
              f"Text of the page (may be cut):\n{ctx['text'] or '(could not read the page)'}")
    d = claude(draft_system(cfg), prompt, DRAFT_SCHEMA)
    lang = (d.get("language") or "en").lower()
    original = f"{d['subject']}\n{d['body']}"
    edit = claude(humanize_system(lang), f"Subject: {d['subject']}\n\n{d['body']}", EDIT_SCHEMA)
    left = tells(edit["subject"], edit["body"], lang, original)
    if left:
        edit = claude(humanize_system(lang), f"The checker still finds: {'; '.join(left)}. Fix them, keeping every "
                      f"number and date of the original.\n\nOriginal:\n{original}\n\n"
                      f"Subject: {edit['subject']}\n\n{edit['body']}", EDIT_SCHEMA)
        left = tells(edit["subject"], edit["body"], lang, original)
    body = edit["body"].strip()
    return {"lang": lang, "ai_company": bool(d.get("ai_company")), "offer": _one_line(d.get("offer"), 80),
            "subject": _one_line(edit["subject"], 120), "body": f"{body}\n\n{footer(cfg, lang)}", "tells": left}


# ---------------------------------------------------------------- the step each look runs

def thread_key(action_key: str) -> str:
    """The room thread of an action's card; the card and every reply about it use the same one."""
    from automation.watch import short_hash  # noqa: PLC0415
    return "card:" + short_hash(action_key)


def title_of(line: str, domain: str) -> str:
    m = re.match(r'^"(.+?)" · ', line or "")
    return m.group(1) if m else domain


def eligible(state: dict, sheet: dict, live: bool, t: dt.datetime) -> list:
    """Get listed actions whose card went out, whose row is still New, on a site we have not handled (or only drafted,
    once sending is on). Strongest first, then oldest."""
    done = state.setdefault("outreach", {})
    out = []
    for key, act in state.get("actions", {}).items():
        if act.get("type") != "Get listed" or not act.get("sent_at"):
            continue
        row = sheet.get(act.get("id") or "")
        if not row or (row.get("Status") or "New") != "New":
            continue
        site = base_domain(site_of(key))
        prev = done.get(site)
        if prev and not (live and prev.get("status") == "drafted"):
            continue  # sent, no address, given up, or a draft waiting for sending to be switched on
        if prev and prev.get("retry_after") and t < dt.datetime.fromisoformat(prev["retry_after"]):
            continue
        out.append((key, act, site))
    level = {"High": 0, "Medium": 1, "Low": 2}
    return sorted(out, key=lambda x: (level.get(x[1].get("level"), 3), x[1].get("sent_at") or ""))


def run(w, state: dict, t: dt.datetime, sheet: Optional[dict]) -> list:
    """One look's outreach. Returns notes for the look's report. `w` is the Watch (claude, send, gws, dry, save)."""
    from automation.watch import CFG, idem, iso, kst_day, parse  # noqa: PLC0415
    cfg = CFG.get("outreach") or {}
    if not cfg.get("enabled") or sheet is None or not w.in_hours(t):
        return []
    live = bool(cfg.get("send"))
    done = state.setdefault("outreach", {})
    day = kst_day(t)
    # live: emails sent today; dry run: drafts made today (so the drafts pace like the emails will)
    today = sum(1 for o in done.values() if (o.get("status") == "sent" and kst_day(parse(o["sent_at"])) == day)
                or (not live and o.get("status") == "drafted" and kst_day(parse(o["at"])) == day))
    notes, handled = [], set()
    for key, act, site in eligible(state, sheet, live, t):
        if site in handled:
            continue  # two cards on one site: one email
        handled.add(site)
        if len(handled) > cfg.get("sites_per_look", 2):
            break
        prev = done.get(site)
        if today >= cfg.get("emails_per_day", 3):
            notes.append(f"outreach: daily cap of {cfg.get('emails_per_day', 3)} reached")
            break
        domain = site_of(key)
        link = act.get("link") or ""
        page_url = "" if "google.com/search" in link else link
        reuse = prev and prev.get("status") == "drafted" and prev.get("to") and prev.get("subject") \
            and t - parse(prev["at"]) < dt.timedelta(days=cfg.get("draft_reuse_days", 14))
        if reuse:
            rec = dict(prev)
        else:
            found = find_contact(w.fetch, page_url, domain, cfg.get("contact_paths", []))
            rec = {"key": key, "id": act.get("id"), "site": site, "at": iso(t), "to": found["email"],
                   "where": found["where"], "contact_page": found["contact_page"]}
            if not found["email"]:
                rec["status"] = "no-contact"
                if not w.dry:
                    done[site] = rec
                    w.save(state)
                notes.append(f"outreach: {domain}: no address found")
                post(w, act, key, rec, live, idem)
                append(w, cfg, t, rec, "No email found")
                continue
            ctx = {"title": title_of(act.get("line"), domain), "domain": domain, "page_url": page_url,
                   "why": "", "line": act.get("line") or "", "text": found["text"]}
            try:
                rec.update(write_email(w.claude, cfg, ctx))
            except Exception as e:  # noqa: BLE001  (Claude down: try this site again on a later look)
                notes.append(f"outreach: {domain}: could not write the email ({_one_line(str(e), 100)})")
                continue
        if live and not w.dry:
            payload = {"from": cfg["from"], "to": [rec["to"]], "subject": rec["subject"], "text": rec["body"],
                       "reply_to": cfg.get("reply_to") or cfg["from"]}
            pdf = attachment(cfg, rec.get("lang") or "en")
            if pdf:
                payload["attachments"] = [{"filename": cfg.get("attachment_name", "Trina-AX-overview.pdf"),
                                           "content": base64.b64encode(pdf.read_bytes()).decode()}]
            try:
                rec["message_id"] = w.mail(payload, idem(f"outreach:{site}:{rec['at']}"))
            except OutreachError as e:
                if e.setup:
                    notes.append(f"outreach: not sending ({e})")
                    break
                # the draft is kept, so a retry sends exactly the same email
                rec.update(status="drafted", error=str(e), fails=rec.get("fails", 0) + 1)
                if e.maybe_sent:
                    rec["status"] = "unknown"  # never retried by itself: a person checks the Sent folder
                elif rec["fails"] >= 3:
                    rec["status"] = "failed"
                else:
                    rec["retry_after"] = iso(t + dt.timedelta(days=1))
                notes.append(f"outreach: {domain}: not sent ({e})")
                if not w.dry:
                    done[site] = rec
                    w.save(state)
                if rec["status"] != "drafted":
                    post(w, act, key, rec, live, idem)
                    append(w, cfg, t, rec, "Maybe sent (check)" if rec["status"] == "unknown" else "Failed")
                continue
            rec.update(status="sent", sent_at=iso(t))
            rec.pop("retry_after", None)
        else:
            rec["status"] = "drafted"
        today += 1
        if not w.dry:
            done[site] = rec
            w.save(state)
        notes.append(f"outreach: {domain}: {'emailed ' + rec['to'] if rec['status'] == 'sent' else 'draft for ' + rec['to']}")
        post(w, act, key, rec, live, idem)
        append(w, cfg, t, rec, "Sent" if rec["status"] == "sent" else "Draft (not sent)")
    return notes


def watch_cfg() -> dict:
    from automation.watch import CFG  # noqa: PLC0415
    return CFG.get("outreach") or {}


def notice(act: dict, rec: dict, live: bool) -> tuple:
    rid = act.get("id") or ""
    if rec["status"] == "no-contact":
        title = f"No email found for {rec['site']} ({rid})"
        lines = ["No address on the page, the home page or its contact/about pages, so nothing was sent.",
                 f"Contact page: {rec['contact_page']}" if rec.get("contact_page") else "No contact page found either.",
                 "Someone can still ask by hand through the site."]
        return title, "\n".join(lines)
    if rec["status"] in ("failed", "unknown"):
        title = (f"Email to {rec['site']} ({rid}) may have gone out" if rec["status"] == "unknown"
                 else f"Email to {rec['site']} ({rid}) could not be sent")
        first = ("Resend did not answer, so it is not sent again by itself. Check the Sent folder of contact@trina.app."
                 if rec["status"] == "unknown" else "Resend refused it 3 times; it is not tried again.")
        return title, "\n".join([first, f"To: {rec.get('to')}", f"Last error: {rec.get('error')}",
                                 f"Subject: {rec.get('subject')}"])
    if rec["status"] == "sent":
        title = f"Email sent to {rec['site']} ({rid})"
        head = [f"To: {rec['to']} · from contact@trina.app · replies come to that inbox"]
    else:
        title = f"Email draft for {rec['site']} ({rid}), not sent yet"
        head = [f"Would go to: {rec['to']} (dry run, nothing was emailed)"]
    pdf = attachment(watch_cfg(), rec.get("lang") or "en")
    lines = head + [f"Offer: {rec['offer']}", f"Address found on: {rec['where']}",
                    f"Attachment: {pdf.name}" if pdf else "Attachment: none", f"Subject: {rec['subject']}",
                    "----", rec["body"]]
    if rec.get("tells"):
        lines.insert(3, "Humanizer still flags: " + ", ".join(rec["tells"]))
    return title, "\n".join(lines)


def post(w, act: dict, key: str, rec: dict, live: bool, idem: Callable) -> None:
    title, text = notice(act, rec, live)
    if w.dry:
        w.say(f"--- [would reply in the card's thread] {title}\n{text}")
        return
    try:
        w.send(title, text, act.get("link") or rec.get("where"), thread=thread_key(key),
               idem=idem(f"outreach-notice:{rec['site']}:{rec['status']}"))
    except NotifyError as e:
        w.report["events"].append(f"outreach notice not posted: {e}")


def append(w, cfg: dict, t: dt.datetime, rec: dict, status: str) -> None:
    """One append-only row in the Outreach tab."""
    if w.dry:
        return
    from automation.watch import SHEET_ID  # noqa: PLC0415
    tab = cfg.get("tab", "Outreach")
    try:
        meta = w.gws("sheets", "spreadsheets", "get",
                     params={"spreadsheetId": SHEET_ID, "fields": "sheets(properties(sheetId,title))"})
        sheets = [s["properties"] for s in meta.get("sheets", [])]
        if not any(s["title"] == tab for s in sheets):
            w.gws("sheets", "spreadsheets", "batchUpdate", params={"spreadsheetId": SHEET_ID},
                  body={"requests": [{"addSheet": {"properties": {"title": tab, "gridProperties": {"frozenRowCount": 1}}}}]})
            w.gws("sheets", "spreadsheets", "values", "update",
                  params={"spreadsheetId": SHEET_ID, "range": f"'{tab}'!A1:G1", "valueInputOption": "RAW"},
                  body={"values": [TAB_HEADER]})
        w.gws("sheets", "spreadsheets", "values", "append",
              params={"spreadsheetId": SHEET_ID, "range": f"'{tab}'!A:G", "valueInputOption": "RAW",
                      "insertDataOption": "OVERWRITE"},
              body={"values": [[t.strftime("%Y-%m-%d %H:%M"), rec.get("id") or "", rec["site"], rec.get("to") or "",
                                rec.get("offer") or "", rec.get("subject") or "", status]]})
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        w.report["events"].append(f"outreach: Outreach tab not updated ({_one_line(str(e), 120)})")


# ---------------------------------------------------------------- command line

def main(argv: Optional[list] = None) -> int:
    from automation import watch  # noqa: PLC0415
    parser = argparse.ArgumentParser(prog="python3 -m automation.outreach")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("preview", help="write the email for one action (e.g. A-017); sends and posts nothing")
    p.add_argument("action_id")
    sub.add_parser("status", help="what was emailed, drafted or had no address")
    args = parser.parse_args(argv)
    state = watch.load_state()
    if args.command == "status":
        for site, o in sorted(state.get("outreach", {}).items(), key=lambda kv: kv[1].get("at", "")):
            print(f"{o.get('at', '')[:16]}  {o.get('id', ''):6} {o.get('status', ''):10} {site:28} {o.get('to', '')}")
        return 0
    hit = next(((k, a) for k, a in state.get("actions", {}).items() if a.get("id") == args.action_id), None)
    if not hit:
        print(f"no action {args.action_id}", file=sys.stderr)
        return 1
    key, act = hit
    cfg = watch.CFG["outreach"]
    domain = site_of(key)
    link = act.get("link") or ""
    page_url = "" if "google.com/search" in link else link
    found = find_contact(http_fetch, page_url, domain, cfg.get("contact_paths", []))
    print(f"site {domain} · address: {found['email'] or '(none)'} · found on {found['where'] or '-'}")
    ctx = {"title": title_of(act.get("line"), domain), "domain": domain, "page_url": page_url, "why": "",
           "line": act.get("line") or "", "text": found["text"]}
    mail = write_email(watch.claude_json, cfg, ctx)
    print(f"offer: {mail['offer']} · AI company: {mail['ai_company']} · language: {mail['lang']}")
    print(f"humanizer flags left: {', '.join(mail['tells']) or 'none'}")
    print(f"Subject: {mail['subject']}\n\n{mail['body']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
