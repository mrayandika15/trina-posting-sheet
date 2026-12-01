"""Reply drafts: after a "Reply in a thread" card goes out, community-humanizer writes the reply.

  python3 -m automation.reply_drafts preview A-011    (write the draft for one action; posts nothing)

community-humanizer (~/.claude/skills/community-humanizer) reads real comments from other threads of the same subreddit
or Clien board and writes three drafts in that community's own voice; a small model picks the one that reads most
human. Each look takes at most `per_look` thread cards whose Actions row is still New and puts that draft in the
card's thread in the AX Marketing room, as is (the tool's own advice: polishing it afterwards makes it read like AI
again). Nothing is posted anywhere: a person reads it, fixes anything that isn't true, and posts it themselves.

It refuses political threads and communities whose rules ban AI-written content; the refusal goes to the thread so
nobody pastes an AI reply there. Trina AX may be mentioned only with the disclosure the brief asks for ("I'm on the team
that built this"); a draft that names Trina AX without it is flagged in the note.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from automation.notify import NotifyError, _one_line

# The full repo checkout first: the tool reads community profiles from communities/ at the repo root, which the
# `npx skills` install (~/.agents/skills) leaves out, so the installed copy crashes on every reply.
VOICE_DIRS = [Path("~/potenlab/community-humanizer/skills/community-humanizer").expanduser(),
              Path("~/.claude/skills/community-humanizer").expanduser(),
              Path("~/.agents/skills/community-humanizer").expanduser()]
POST_URL = re.compile(r"^https://(www\.|old\.)?reddit\.com/r/[^/]+/comments/[a-z0-9]+|^https://(www\.|m\.)?clien\.net/service/board/",
                      re.I)
DISCLOSED = re.compile(r"\b(I|we)('m| am|'re| are)? (on the team|work on|built|made|building|one of the (devs|makers))|"
                       r"\bour (team|project)\b|disclosure|full disclosure|(제가|저희가?) (만든|만들고|개발)", re.I)
TRINA = re.compile(r"trina", re.I)


class DraftError(RuntimeError):
    """community-humanizer gave no draft. `refused`: it said why (political thread, AI content banned)."""

    def __init__(self, msg: str, refused: bool = False):
        super().__init__(msg)
        self.refused = refused


def voice_bin() -> Optional[Path]:
    return next((d / "bin" / "voice.mjs" for d in VOICE_DIRS if (d / "bin" / "voice.mjs").exists()), None)


def run_voice(url: str, point: str, timeout: int = 900) -> dict:
    """community-humanizer's reply command, as JSON: {community, pick, drafts: [{type, text}]}."""
    node, voice = shutil.which("node"), voice_bin()
    if not node or not voice:
        raise DraftError("community-humanizer or node is not installed on this Mac")
    try:
        r = subprocess.run([node, str(voice), "reply", url, "--point", point, "--json"], capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise DraftError(f"community-humanizer took longer than {timeout // 60} minutes") from None
    if r.returncode != 0:
        lines = [x for x in (r.stderr or "").strip().splitlines() if x.strip() and not x.startswith("Node.js v")]
        crash = next((x for x in lines if re.match(r"^\w*Error:", x)), "")
        msg = _one_line(crash or (lines[-1] if lines else "no message"), 300)
        refused = bool(re.search(r"political|정치|bans AI|AI로 쓴 글을 금지|Only Reddit and Clien|Not enough real comments", msg))
        raise DraftError(msg, refused=refused)
    try:
        out = json.loads(r.stdout)
        out["drafts"][out["pick"]]["text"]  # noqa: B018  (shape check)
        return out
    except (ValueError, KeyError, IndexError, TypeError):
        raise DraftError("community-humanizer returned something unreadable") from None


def rules_note(link: str) -> list:
    """The community's rules that matter before mentioning Trina AX, from community-humanizer's profiles."""
    m = re.search(r"reddit\.com/r/([^/]+)", link or "", re.I)
    c = re.search(r"clien\.net/service/board/([^/?]+)", link or "", re.I)
    platform, name = ("reddit", m.group(1)) if m else ("clien", c.group(1)) if c else ("", "")
    if not platform:
        return []
    voice = voice_bin()
    f = voice.parents[3] / "communities" / platform / f"{name.lower()}.json" if voice and len(voice.parents) > 3 else None
    rules_url = (f"https://www.reddit.com/r/{name}/about/rules" if platform == "reddit"
                 else "https://www.clien.net/service/board/rule")
    try:
        rules = json.loads(f.read_text()).get("rules") or {}
    except (OSError, ValueError, AttributeError):
        return [f"Rules: no profile for this community yet; read {rules_url} before mentioning Trina AX."]
    out = []
    if rules.get("ai_content") == "disclosure required":
        out.append("Rules: this community requires saying when a post is AI-assisted.")
    promo = "; ".join(_one_line(x, 120) for x in (rules.get("self_promotion_rules") or [])[:3])
    if promo:
        out.append(f"Rules on self-promotion: {promo} ({rules.get('source') or rules_url})")
    return out


def point_for(act: dict) -> str:
    """What the reply should get across. Facts only from config/brief.md; the disclosure is required."""
    angle = (act.get("angle") or "").strip()
    return ("Answer what they actually asked first. Mention Trina AX only if it really helps with that: it's an "
            "open-source server one person sets up for the whole team, so everyone's AI (Claude Code or Codex) starts "
            "from the team's shared files and skills, and every file is checked as the person who asked "
            "(https://github.com/trina-app/trina-ax). If you mention it, say plainly you're on the team that built it, "
            "and say what the alternatives do well. No hype, no asking for upvotes or stars."
            + (f" Angle: {angle}" if angle else ""))


def check(text: str) -> list:
    """What a person must fix before posting."""
    flags = []
    if TRINA.search(text) and not DISCLOSED.search(text):
        flags.append("names Trina AX without saying we built it: add \"I'm on the team that built it\" before posting")
    return flags


def eligible(state: dict, sheet: dict, max_tries: int) -> list:
    out = []
    for key, act in state.get("actions", {}).items():
        if act.get("type") != "Reply in a thread" or not act.get("sent_at") or not POST_URL.match(act.get("link") or ""):
            continue
        row = sheet.get(act.get("id") or "")
        if not row or (row.get("Status") or "New") != "New":
            continue
        rd = act.get("reply_draft") or {}
        if rd.get("status") in ("posted", "refused") or rd.get("tries", 0) >= max_tries:
            continue
        out.append((key, act))
    return sorted(out, key=lambda ka: ka[1]["sent_at"], reverse=True)  # fresh threads first: replies matter early


def run(w, state: dict, t: dt.datetime, sheet: Optional[dict]) -> list:
    """One look's reply drafts. `w` is the Watch (voice, send, dry, save, in_hours)."""
    from automation.watch import CFG, idem, iso, kst_day  # noqa: PLC0415
    cfg = CFG.get("reply_drafts") or {}
    if not cfg.get("enabled") or sheet is None or not w.in_hours(t):
        return []
    today = sum(1 for a in state.get("actions", {}).values()
                if (a.get("reply_draft") or {}).get("status") == "posted" and kst_day(
                    dt.datetime.fromisoformat(a["reply_draft"]["at"])) == kst_day(t))
    notes = []
    for key, act in eligible(state, sheet, cfg.get("max_tries", 2))[:cfg.get("per_look", 1)]:
        if today >= cfg.get("per_day", 4):
            notes.append(f"reply drafts: daily cap of {cfg.get('per_day', 4)} reached")
            break
        rd = dict(act.get("reply_draft") or {})
        try:
            res = w.voice(act["link"], point_for(act), cfg.get("timeout_s", 900))
        except DraftError as e:
            rd.update(at=iso(t), tries=rd.get("tries", 0) + 1, error=str(e))
            if e.refused:
                rd["status"] = "refused"
                title = f"No reply draft for {act['id']}: community-humanizer declined"
                text = "\n".join([str(e), "Don't paste an AI-written reply here; if anyone replies, write it by hand.",
                                  f"Thread: {act['link']}"])
                notes.append(f"reply drafts: {act['id']} declined ({_one_line(str(e), 100)})")
            else:
                title = text = ""
                notes.append(f"reply drafts: {act['id']} failed, tries again later ({_one_line(str(e), 100)})")
            if not w.dry:
                act["reply_draft"] = rd
                w.save(state)
            if title:
                post(w, key, act, title, text, idem(f"reply-draft:{key}:refused"))
            continue
        pick = res["drafts"][res["pick"]]
        others = [d for i, d in enumerate(res["drafts"]) if i != res["pick"]]
        flags = check(pick["text"])
        title = f"Reply draft for {res.get('community') or 'this thread'} ({act['id']})"
        lines = [f"Written by community-humanizer in {res.get('community') or 'the community'}'s own voice. Nothing was "
                 "posted: read it, fix anything that isn't true for you, then post it yourself."]
        lines += [f"Fix before posting: {f}" for f in flags]
        lines += rules_note(act["link"])
        lines += ["----", pick["text"].strip()]
        for d in others:
            lines += ["----", f"Other draft ({d.get('type')}):", d["text"].strip()]
        rd.update(status="posted", at=iso(t), tries=rd.get("tries", 0) + 1, community=res.get("community"),
                  flags=flags)
        rd.pop("error", None)
        if w.dry:
            w.say(f"--- [would reply in the card's thread] {title}\n" + "\n".join(lines))
            continue
        act["reply_draft"] = rd
        w.save(state)
        today += 1
        post(w, key, act, title, "\n".join(lines), idem(f"reply-draft:{key}"))
        notes.append(f"reply drafts: {act['id']} draft posted ({res.get('community')})")
    return notes


def post(w, key: str, act: dict, title: str, text: str, idem_key: str) -> None:
    from automation.outreach import thread_key  # noqa: PLC0415
    if w.dry:
        w.say(f"--- [would reply in the card's thread] {title}\n{text}")
        return
    try:
        w.send(title, text, act.get("link"), thread=thread_key(key), idem=idem_key)
    except NotifyError as e:
        w.report["events"].append(f"reply draft not posted: {e}")


def main(argv: Optional[list] = None) -> int:
    from automation import watch  # noqa: PLC0415
    parser = argparse.ArgumentParser(prog="python3 -m automation.reply_drafts")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("preview", help="write the reply draft for one action (e.g. A-011); posts nothing")
    p.add_argument("action_id")
    args = parser.parse_args(argv)
    state = watch.load_state()
    act = next((a for a in state.get("actions", {}).values() if a.get("id") == args.action_id), None)
    if not act or not POST_URL.match(act.get("link") or ""):
        print(f"{args.action_id}: no Reddit or Clien thread link", file=sys.stderr)
        return 1
    try:
        res = run_voice(act["link"], point_for(act), watch.CFG["reply_drafts"].get("timeout_s", 900))
    except DraftError as e:
        print(f"no draft: {e}", file=sys.stderr)
        return 1
    pick = res["drafts"][res["pick"]]
    print(f"{res.get('community')} · picked draft {res['pick'] + 1} of {len(res['drafts'])} ({pick.get('type')})")
    for f in check(pick["text"]) + rules_note(act["link"]):
        print(f"note: {f}")
    print(f"\n{pick['text']}")
    for i, d in enumerate(res["drafts"]):
        if i != res["pick"]:
            print(f"\n--- other draft ({d.get('type')}) ---\n{d['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
