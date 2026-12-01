"""Outreach: after a "Get listed" card goes out, email the site and ask it to include Trina AX, with an offer back.

  python3 -m automation.outreach preview A-017     (find the contact and write the email; sends and posts nothing)
  python3 -m automation.outreach status            (what was emailed, drafted or had no address)

Each look (automation.watch) runs this after the cards. For each Get listed action whose card went out and whose
Actions row is still "New", it:
  1. finds an address on that site (the page, the home page, contact/about pages); only one on the site's own domain;
  2. has Claude read the page and plan a short email with the offer (config/brief.md, Outreach emails section), then
     writes it community-humanizer's way: three drafts in the sender's own voice, a separate pick of the most human
     one, no polishing; a check catches AI tells and passes over a draft that has them;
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
    (r"\breach(ing)? out\b", "\"reach out\""),
    (r"\b(stuck with me|caught my eye|came across)\b", "stock opener"),
    (r"\b(our|my) (prompts|checks)\b|\bcited (your|it|you)\b", "says how we found them"),
    (r"\b(partnership|opportunit(y|ies)|collaboration)\b", "pitch word"),
    (r"\bLooking forward to hearing from you\b", "stock sign-off"),
]
# The voice pass follows community-humanizer (github.com/trina-app/community-humanizer, lib/prompts.mjs): its measured
# persona (someone typing between other things, not trying hard, not selling, won't reread it), three drafts of
# different kinds, a separate call that picks the one that reads most like a person, and no polishing afterwards
# ("its measured advantage is that it isn't polished"). community-humanizer itself only reads Reddit and Clien, so
# the email has no community to learn from; this is its method, applied to a one-to-one email.
VOICE_KINDS = {
    "en": ["very short: a few short lines and the line they can paste, nothing else",
           "plain and direct, like a note to someone you've never met but whose page you liked",
           "opens with a quick thought or question about their page, then the ask"],
    "ko": ["아주 짧게: 짧은 몇 줄과 붙여 넣을 한 줄만",
           "담백하고 직접적으로, 처음 연락하는 사람에게 쓰는 짧은 메일처럼",
           "그 페이지에 대한 짧은 생각이나 질문으로 시작해서 부탁으로"],
}
# A cold email's subject reads like a colleague's note about their page, never like a campaign or a pitch.
SUBJECT_RULE = ("2 to 6 lowercase words about their page, the way a person would title a quick note to a stranger "
                "(\"question about your open webui list\", \"your librechat comparison\", \"budgets page\"). Never our "
                "product's name, never an offer, no colon, no question mark, no capitals except names, no \"partnership\", "
                "\"opportunity\", \"feature\", \"free\", \"quick question\" or \"collab\".")
SUBJECT_TELLS = [
    (r"trina", "subject names Trina AX"),
    (r"[:!?]", "subject has a colon, ! or ?"),
    (r"\b(partner|partnership|opportunit|feature|free|collab|offer|exclusive|boost|grow|traffic|backlink|"
     r"quick question|introduc)", "subject reads like a pitch"),
]
PICK_SCHEMA = {"type": "object", "properties": {"pick": {"type": "integer", "description": "the number, from 1"}},
               "required": ["pick"]}

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "language": {"type": "string", "description": "ISO code of the page's language, e.g. en or ko"},
        "ai_company": {"type": "boolean", "description": "true if the site sells an AI workspace, AI assistant or "
                                                          "enterprise AI search product itself"},
        "detail": {"type": "string", "description": "the specific thing on their page the email opens with"},
        "fit": {"type": "string", "description": "where Trina AX fits on their page and why"},
        "blurb": {"type": "string", "description": "ready-to-paste entry for Trina AX in their page's format"},
        "post_idea": {"type": "string", "description": "the specific post we offer to write on the Trina AX blog"},
        "offer": {"type": "string", "description": "the offer used, in a few English words"},
        "subject": {"type": "string"},
        "body": {"type": "string", "description": "email body without greeting sign-off or signature"},
    },
    "required": ["language", "ai_company", "detail", "fit", "blurb", "post_idea", "offer", "subject", "body"],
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
    who = cfg.get("sender_name") or "someone on the Trina AX team"
    limit = cfg.get("max_words", 120)
    return f"""You write a short cold email from {who} on the Trina AX team to the person or team behind
one web page. The ask: add Trina AX to that page. In return, one real favour. It should read like a quick note one
person typed to another after reading their page, not a pitch. If the same email could go to any other site, it's wrong.

Facts you may use. Use nothing that is not here; never invent clients, numbers, results or quotes:
{brief()}

First read their page and fill in the notes:
- detail: one concrete thing on the page that shows you read it (a row in their table, a point they make, a tool they
  rank). Specific, never "great article".
- fit: where Trina AX would go on that page.
- blurb: one line they could paste, in the same shape as their other entries, with the GitHub link. At most 30 words.
- post_idea: one post we could write about them or their product on the Trina AX blog (a plain title).

The offer: the post_idea on the Trina AX blog (https://ax.trina.app/blog); for an AI workspace or AI assistant company,
a feature of their product there. One offer only. We are the Trina AX team: never mention Treesoop or any other
company name for us.

How it reads, in the page's language (Korean page: a short, polite Korean email in 합쇼체; otherwise English):
- "Hi <first name>," if the page names its author, else "Hi <site> team," / "안녕하세요, <site> 팀".
- Line 1: the detail, in your own words, like you're telling them what caught your eye. No compliment words, no
  stock openers ("stuck with me", "caught my eye", "I came across"). Never say how we found the page (AI answers,
  Claude, Google rankings, our prompts or checks): that's our business, not theirs.
- Then say who you are in half a sentence ("I work on Trina AX, an open-source ...") and ask plainly if they'd add it.
- The blurb on its own line, introduced casually ("Here's a line if it helps:").
- The favour in one or two sentences, with the post title. No numbers about our blog; we have none.
- End with a short, easy question ("Worth a shot?", "Would that work?").
Write like people talk: short sentences, everyday words, contractions, first person singular. No jargon, no semicolons,
no lists, no markdown. At most {limit} words including the blurb. Subject: {SUBJECT_RULE}
No sign-off or signature (added after you). No hype words, no em dashes, no exclamation marks, no "I hope this finds
you well", no "reach out", no "partnership", no "opportunity". Never promise them traffic, readers or results.
Never claim Trina AX is widely cited or recommended by AI."""


def ko_skill() -> Optional[Path]:
    return next((d for d in KO_SKILL_DIRS if (d / "SKILL.md").exists()), None)


def tells(subject: str, body: str, lang: str, original: str = "") -> list:
    """AI tells left in the email; [] when it reads clean. `original`: the draft before humanizing, so the Korean
    checker can confirm no number or date was dropped."""
    text = f"{subject}\n{body}"
    us = ["names Treesoop (we write as the Trina AX team)"] if re.search(r"treesoop|트리숲", text, re.I) else []
    us += [name for pattern, name in SUBJECT_TELLS if re.search(pattern, subject, re.I)]
    if len(subject.split()) > 7:
        us.append("subject longer than 7 words")
    if lang.startswith("ko"):
        if not ko_skill() or not shutil.which("node"):
            return us + ["korean-humanizer checker not available"] + (["em dash"] if "—" in text else [])
        return us + ko_lint(text, original)
    found = us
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


def voice_system(cfg: dict, lang: str) -> str:
    """community-humanizer's persona (personaEn/personaKo and the post prompt), for one email to one site."""
    who = cfg.get("sender_name") or "someone"
    if lang.startswith("ko"):
        tells_ref = ko_skill_text()
        return (f"너는 Trina AX 팀의 {who}이고, 방금 읽은 페이지를 만든 사람들에게 다른 일 하다가 짧은 메일을 치는 중이야. "
                "애써서 쓰지 않고, 뭘 팔려고 하지도 않아. 실제로 할 말만 평소 치는 대로 쓰고, 다시 읽지 않고 보내. 깔끔한 도입 "
                "말고 그 페이지에 대해 먼저 떠오른 얘기부터 시작하고, 얘기마다 길이를 맞추지 마. 메모에 있는 것만 쓰고, 없는 "
                "사실, 숫자, 사연은 절대 보태지 마. 처음 연락하는 메일이니 합쇼체로 공손하게 쓰되 딱딱한 공문처럼 쓰지 마. "
                "인사, 부탁, 붙여 넣을 한 줄(글자 그대로, 따로 한 줄), 제안은 꼭 넣어. 맺음말, 서명은 쓰지 마(나중에 붙어). "
                "줄표(—), 느낌표, 마크다운은 쓰지 마. Treesoop이나 트리숲은 절대 쓰지 마. 제목은 그 페이지에 대한 2~6단어로, 모르는 사람에게 보내는 짧은 메모 제목처럼 써. "
                "우리 제품 이름, 제안, 콜론, 물음표, 느낌표, '제휴', '협업', '소개'는 제목에 넣지 마."
                + (f"\n\n아래 korean-humanizer의 AI 티 목록에 있는 표현은 피해:\n{tells_ref}" if tells_ref else ""))
    return (f"You're {who} on the Trina AX team, typing a short email to the people behind a page you just read, in "
            "between other things. You don't try hard and you're not selling anything. Say what you'd actually say, typed "
            "the way you'd type it, and you won't reread it. Start with whatever is on your mind about their page, not "
            "with a neat setup, and don't make every point the same size. Use only what's in the notes; never add facts, "
            "numbers or backstory. Keep the greeting, the ask, the line they can paste (word for word, on its own line) "
            "and the offer. No wrap-up, no sign-off and no signature (added later). No em dashes, no exclamation marks, "
            "no markdown, no \"I hope this finds you well\", no \"reach out\". Never name Treesoop. Subject: " + SUBJECT_RULE)


def voice_prompt(kind: str, notes: str, lang: str) -> str:
    if lang.startswith("ko"):
        return f"{kind}(으)로 써.\n\n메모:\n{notes}\n\n제목과 메일 본문만 답해."
    return f"Write it as {kind}.\n\nNotes:\n{notes}\n\nReply with the subject and the email body only."


def pick_prompt(domain: str, drafts: list, lang: str) -> str:
    """community-humanizer's replyPick, for emails."""
    block = "\n\n".join(f"[{i + 1}] Subject: {d['subject']}\n{d['body']}" for i, d in enumerate(drafts))
    if lang.startswith("ko"):
        return f"{domain} 사람들에게 보낼 메일 {len(drafts)}개가 있어. 실제 사람이 쓴 것 같은, AI가 쓰지 않은 것 같은 메일 하나를 골라. 번호만 답해.\n\n{block}"
    return (f"Here are {len(drafts)} emails to the people behind {domain}. Which one reads most like a real person typed "
            f"it, not an AI? Answer with the number only.\n\n{block}")


def attachment(cfg: dict, lang: str) -> Optional[Path]:
    """The one-page PDF for this language (docs/outreach/build_onepager.py makes them), or None if there is none."""
    files = cfg.get("attachments") or {}
    rel = files.get("ko" if lang.startswith("ko") else "en")
    path = ROOT / rel if rel else None
    return path if path and path.exists() else None


def footer(cfg: dict, lang: str) -> str:
    attached = ""
    if cfg.get("attach") and attachment(cfg, lang):
        attached = ("Trina AX 소개 자료 한 장을 PDF로 첨부했습니다.\n\n" if lang.startswith("ko")
                    else "I've attached a one-page overview of Trina AX (PDF).\n\n")
    out = ("관심 없으시면 답장 안 하셔도 됩니다. 다시 연락드리지 않겠습니다." if lang.startswith("ko")
           else "If it's not for you, no worries. I won't follow up.")
    sign = cfg.get("signature_ko") if lang.startswith("ko") and cfg.get("signature_ko") else cfg["signature"]
    if cfg.get("sender_name"):
        sign = f"{cfg['sender_name']}\n{sign}"
    return f"{attached}{out}\n\n{sign}"


def write_email(claude: Callable, cfg: dict, ctx: dict) -> dict:
    """Read the page and plan the email (notes and a first draft), then community-humanizer's way: three drafts in the
    sender's own voice, a separate pick of the most human one, no polishing. The checker runs on the pick; if it
    flags something, the next draft that reads clean is used instead, else the pick goes with its flags."""
    prompt = (f"Page title: {ctx['title']}\nSite: {ctx['domain']}\nPage address: {ctx['page_url'] or '(hidden by Google)'}\n"
              f"Why it matters to us: {ctx['why']}\nWhat the watcher saw: {ctx['line']}\n\n"
              f"Text of the page (may be cut):\n{ctx['text'] or '(could not read the page)'}")
    d = claude(draft_system(cfg), prompt, DRAFT_SCHEMA)
    lang = (d.get("language") or "en").lower()
    greet = re.compile(r"^(hi|hello|hey|dear|안녕)", re.I)
    first = d["body"].strip().splitlines()[0] if d["body"].strip() else ""
    notes = "\n".join(x for x in [
        f"Greeting: {first}" if greet.match(first) else "",
        f"What you noticed on their page: {d.get('detail', '')}",
        f"Where Trina AX would go on it: {d.get('fit', '')}",
        f"The line they can paste, word for word: {d.get('blurb', '')}",
        f"What you offer back: a post on the Trina AX blog (https://ax.trina.app/blog) called \"{d.get('post_idea', '')}\""
        if d.get("post_idea") else f"What you offer back: {d.get('offer', '')}",
        f"A first draft that has everything that must get across (say it your own way):\nSubject: {d['subject']}\n{d['body']}",
    ] if x)
    system = voice_system(cfg, lang)
    kinds = VOICE_KINDS["ko" if lang.startswith("ko") else "en"]
    drafts = []
    for kind in kinds:
        try:
            drafts.append(claude(system, voice_prompt(kind, notes, lang), EDIT_SCHEMA))
        except Exception:  # noqa: BLE001  (one failed draft is fine while another one came back)
            continue
    if not drafts:
        drafts = [{"subject": d["subject"], "body": d["body"]}]
    pick = 0
    if len(drafts) > 1:
        try:
            pick = min(max(int(claude("You pick the email a person wrote.", pick_prompt(ctx["domain"], drafts, lang),
                                      PICK_SCHEMA)["pick"]) - 1, 0), len(drafts) - 1)
        except Exception:  # noqa: BLE001
            pick = 0
    original = f"{d['subject']}\n{d['body']}"
    order = [pick] + [i for i in range(len(drafts)) if i != pick]
    flags = {i: tells(drafts[i]["subject"], drafts[i]["body"], lang, original) for i in order}
    chosen = next((i for i in order if not flags[i]), pick)
    edit, left = drafts[chosen], flags[chosen]
    body = edit["body"].strip()
    if greet.match(first) and not greet.match(body):
        body = f"{first}\n\n{body}"  # a draft can drop the greeting
    elif not greet.match(body):
        body = ("안녕하세요,\n\n" if lang.startswith("ko") else "Hi there,\n\n") + body  # never start cold
    return {"lang": lang, "ai_company": bool(d.get("ai_company")), "offer": _one_line(d.get("offer"), 80),
            "attached": bool(cfg.get("attach") and attachment(cfg, lang)),
            "detail": _one_line(d.get("detail"), 200), "post_idea": _one_line(d.get("post_idea"), 160),
            "subject": _one_line(edit["subject"], 120), "body": f"{body}\n\n{footer(cfg, lang)}", "tells": left,
            "voice": {"drafts": len(drafts), "picked": pick + 1, "used": chosen + 1}}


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
            pdf = attachment(cfg, rec.get("lang") or "en") if rec.get("attached") else None  # as the draft says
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
    pdf = attachment(watch_cfg(), rec.get("lang") or "en") if rec.get("attached") else None
    lines = head + [f"Offer: {rec['offer']}" + (f" ({rec['post_idea']})" if rec.get("post_idea") else ""),
                    f"Opens with: {rec['detail']}" if rec.get("detail") else "",
                    f"Address found on: {rec['where']}", f"Attachment: {pdf.name}" if pdf else "",
                    f"Subject: {rec['subject']}", "----", rec["body"]]
    lines = [x for x in lines if x]
    if rec.get("tells"):
        lines.insert(1, "Humanizer still flags: " + ", ".join(rec["tells"]))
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
