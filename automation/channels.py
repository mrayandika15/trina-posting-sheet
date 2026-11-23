"""Channel adapters. Every adapter returns {outcome, url, error, clicked}.

outcome: rehearsed | published | needs_human | failed | unknown | not_enabled
`clicked` is True whenever the post may have gone out. Only an explicit clicked=False is proof
that it did not, so anything unparseable counts as clicked.

Rehearsal scripts are generated without the Post-click code, so they cannot publish.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from automation import policy

ENV_FILE = Path("~/.config/trina-launch/env").expanduser()
ENV_KEYS = ("TRINA_ROOM_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "ASIDE_PROFILE")
ASIDE_TIMEOUT = 150  # the REPL itself stops at 120s
DISCORD_LIMIT = 2000
WEBHOOK_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$")
SECRET_RE = re.compile(r"https://\S*(?:webhook|hooks)\S*|(?:token|key|secret)=\S+", re.I)
PERMALINKS = {
    "X": r"^https://(?:x|twitter)\.com/{handle}/status/\d+",
    "Threads": r"^https://www\.threads\.(?:com|net)/@{handle}/post/[\w-]+",
}


def redact(text: object) -> str:
    return SECRET_RE.sub("[redacted]", str(text))[:500]


def load_secrets(path: Path | None = None) -> dict:
    """KEY=VALUE lines; comments are ignored. Never print the result."""
    out: dict[str, str] = {}
    try:
        lines = Path(path or ENV_FILE).read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = re.sub(r"^export\s+", "", line).split("=", 1)
        key = key.strip()
        if key in ENV_KEYS:
            out[key] = value.strip().strip("'\"")
    return out


def _result(outcome: str, url: str = "", error: str = "", clicked: bool = False) -> dict:
    return {"outcome": outcome, "url": url, "error": redact(error) if error else "", "clicked": clicked}


# ---------- X and Threads through Aside ----------

SITES = {
    "X": {
        "home": "https://x.com/home",
        "compose": "https://x.com/compose/post",
        "box": '[data-testid="tweetTextarea_0"]',
        "handle": 'a[data-testid="AppTabBar_Profile_Link"]',
        "profile": "https://x.com/{handle}",
        "item": 'article[data-testid="tweet"]',
        "link": '/status/',
    },
    "Threads": {
        "home": "https://www.threads.com/",
        "compose": "https://www.threads.com/intent/post",
        "box": '[role="dialog"] [contenteditable="true"]',
        "handle": '[role="navigation"] a[href^="/@"], nav a[href^="/@"]',
        "profile": "https://www.threads.com/@{handle}",
        "item": 'div[data-pressable-container="true"]',
        "link": '/post/',
    },
}

SCRIPT = r"""
const CFG = __CFG__;
let clicked = false;
const emit = (o) => console.log('@@RESULT ' + JSON.stringify({ clicked, ...o }));
const norm = (s) => (s || '').replace(/ /g, ' ').replace(/\s+/g, ' ').trim();
const clean = (h) => (h || '').replace(/^\/?@?/, '').split(/[/?#]/)[0].toLowerCase();

async function signedInHandle(tab) {
  for (let i = 0; i < 16; i++) {
    const found = await tab.evaluate((sel) => [...document.querySelectorAll(sel)].map((a) => a.getAttribute('href')), CFG.site.handle);
    const handles = [...new Set(found.map(clean).filter(Boolean))];
    if (handles.length === 1) return handles[0];
    if (handles.length > 1) return '';
    await sleep(500);
  }
  return '';
}

async function main() {
  const tab = await openTab(CFG.site.home);
  const handle = await signedInHandle(tab);
  if (!handle || handle !== CFG.account.toLowerCase()) {
    emit({ outcome: 'needs_human', error: handle ? 'wrong account signed in' : 'not signed in or account not readable' });
    return;
  }
  await tab.goto(CFG.site.compose);
  const box = tab.locator(CFG.site.box).first();
  await box.waitFor({ state: 'visible', timeout: 15000 });
  await box.click();
  await tab.keyboard.insertText(CFG.text);
  await sleep(500);
  const typed = norm(await box.innerText());
  if (typed !== norm(CFG.text)) {
    await tab.keyboard.press('Meta+a');
    await tab.keyboard.press('Backspace');
    emit({ outcome: 'failed', error: 'composer text does not match the sheet' });
    return;
  }
__ACTION__
}

try {
  await main();
} catch (e) {
  emit({ outcome: clicked ? 'unknown' : 'failed', error: String((e && e.message) || e) });
}
"""

REHEARSE = r"""
  await tab.keyboard.press('Meta+a');
  await tab.keyboard.press('Backspace');
  await sleep(300);
  const left = norm(await box.innerText());
  await closeTab(tab);
  emit({ outcome: left ? 'failed' : 'rehearsed', error: left ? 'composer could not be cleared' : '' });
"""

LIVE = r"""
  const dialog = tab.locator('[role="dialog"]');
  const button = CFG.channel === 'X'
    ? tab.locator('[data-testid="tweetButton"]')
    : dialog.getByRole('button', { name: 'Post', exact: true });
  if (await button.count() !== 1) { emit({ outcome: 'failed', error: 'Post button not found exactly once' }); return; }
  const disabled = await button.getAttribute('aria-disabled');
  if (disabled === 'true') { emit({ outcome: 'failed', error: 'Post button is disabled' }); return; }
  if (norm(await box.innerText()) !== norm(CFG.text)) { emit({ outcome: 'failed', error: 'composer changed before posting' }); return; }
  clicked = true;
  console.log('@@CLICKING');
  await button.click();

  let url = '';
  for (let i = 0; i < 24 && !url; i++) {
    url = await tab.evaluate((part) => {
      const a = [...document.querySelectorAll('[data-testid="toast"] a, [role="alert"] a, [role="status"] a')]
        .find((el) => (el.getAttribute('href') || '').includes(part));
      return a ? a.href : '';
    }, CFG.site.link);
    if (!url) await sleep(500);
  }
  if (!url) {
    await tab.goto(CFG.site.profile);
    await sleep(3000);
    const prefix = norm(CFG.text).slice(0, 40);
    url = await tab.evaluate(([sel, part, want]) => {
      const squash = (s) => (s || '').replace(/\s+/g, ' ');
      for (const item of [...document.querySelectorAll(sel)].slice(0, 6)) {
        if (!squash(item.innerText).includes(want)) continue;
        const a = [...item.querySelectorAll('a')].find((el) => (el.getAttribute('href') || '').includes(part));
        if (a) return a.href.split('?')[0];
      }
      return '';
    }, [CFG.site.item, CFG.site.link, prefix]);
  }
  emit({ outcome: url ? 'published' : 'unknown', url, error: url ? '' : 'posted but permalink not captured' });
"""


def build_script(channel: str, text: str, account: str, live: bool) -> str:
    site = {k: v.replace("{handle}", account) for k, v in SITES[channel].items()}
    cfg = json.dumps({"channel": channel, "text": text, "account": account, "site": site})
    return SCRIPT.replace("__ACTION__", LIVE if live else REHEARSE).replace("__CFG__", cfg)


def parse_output(stdout: str) -> dict | None:
    found = None
    for line in stdout.splitlines():
        idx = line.find("@@RESULT ")
        if idx >= 0:
            try:
                found = json.loads(line[idx + len("@@RESULT "):])
            except ValueError:
                found = None
    return found


def run_aside(script: str, profile: str) -> subprocess.CompletedProcess:
    fd, path = tempfile.mkstemp(prefix="auto-publish-", suffix=".js")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(script)
        return subprocess.run(["aside", "repl", "--profile", profile, "--file", path],
                              capture_output=True, text=True, timeout=ASIDE_TIMEOUT)
    finally:
        os.unlink(path)


def permalink_ok(channel: str, url: str, account: str) -> bool:
    pattern = PERMALINKS[channel].format(handle=re.escape(account))
    return bool(re.match(pattern, url or "", re.I))


def publish_browser(channel: str, text: str, live: bool, secrets: dict,
                    runner: Callable = run_aside) -> dict:
    account = policy.CONFIG["accounts"].get(channel)
    profile = secrets.get("ASIDE_PROFILE")
    if not account:
        return _result("needs_human", error=f"no account configured for {channel}")
    if not profile:
        return _result("needs_human", error="ASIDE_PROFILE is not set")
    try:
        proc = runner(build_script(channel, text, account, live), profile)
    except FileNotFoundError:
        return _result("failed", error="aside CLI not found")
    except subprocess.TimeoutExpired:
        return _result("unknown" if live else "failed", error="aside timed out", clicked=live)
    res = parse_output(proc.stdout or "")
    if res is None:
        return _result("unknown" if live else "failed", error="no result from aside: " + (proc.stderr or "")[-200:],
                       clicked=live)
    was_clicked = res.get("clicked") is not False
    outcome, url, error = res.get("outcome", ""), res.get("url") or "", res.get("error") or ""
    if not live:
        if was_clicked:  # a rehearsal script has no click; treat this as a serious fault
            return _result("unknown", error="rehearsal reported a click", clicked=True)
        return _result(outcome if outcome in ("rehearsed", "needs_human", "failed") else "failed", error=error)
    if was_clicked:
        if outcome == "published" and permalink_ok(channel, url, account):
            return _result("published", url=url.split("?")[0], clicked=True)
        return _result("unknown", url=url, error=error or "permalink not verified", clicked=True)
    return _result(outcome if outcome in ("needs_human", "failed") else "failed", error=error)


# ---------- Discord ----------

def _request(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "User-Agent": "trina-posting-sheet (internal)"})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (URL validated by WEBHOOK_RE)
        return json.loads(resp.read().decode() or "{}")


def publish_discord(text: str, live: bool, secrets: dict, request: Callable = _request) -> dict:
    hook = secrets.get("DISCORD_WEBHOOK_URL") or ""
    if not WEBHOOK_RE.match(hook):
        return _result("needs_human", error="DISCORD_WEBHOOK_URL is missing or malformed")
    if len(text) > DISCORD_LIMIT:
        return _result("needs_human", error=f"text is {len(text)} chars, Discord limit {DISCORD_LIMIT}")
    try:
        info = request(hook)
    except urllib.error.HTTPError as e:
        return _result("needs_human" if e.code in (401, 403, 404) else "failed", error=f"webhook check: HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return _result("failed", error=f"webhook check: {type(e).__name__}")
    if not live:
        return _result("rehearsed")
    try:
        msg = request(hook + "?wait=true", "POST", {"content": text, "allowed_mentions": {"parse": []}})
    except urllib.error.HTTPError as e:
        if e.code < 500 and e.code != 408:  # Discord refused it, so nothing was sent
            return _result("failed", error=f"Discord HTTP {e.code}")
        return _result("unknown", error=f"Discord HTTP {e.code}", clicked=True)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return _result("unknown", error=f"Discord response lost: {type(e).__name__}", clicked=True)
    guild, chan, mid = info.get("guild_id"), msg.get("channel_id"), msg.get("id")
    if not (guild and chan and mid):
        return _result("unknown", error="sent, but the message link could not be built", clicked=True)
    return _result("published", url=f"https://discord.com/channels/{guild}/{chan}/{mid}", clicked=True)


# ---------- dispatch ----------

def implemented(channel: str) -> bool:
    return channel in ("X", "Threads", "Discord")


def publish_linkedin(text: str, live: bool, secrets: dict) -> dict:
    return _result("not_enabled", error="LinkedIn publishing is not enabled")


def publish(channel: str, text: str, live: bool, secrets: dict) -> dict:
    if channel not in policy.CONFIG["auto_channels"]:  # Hacker News, Reddit, GeekNews never get here
        return _result("needs_human", error=f"{channel} is not an automatic channel")
    if not policy.channel_enabled(channel):
        return _result("not_enabled", error=f"{channel} is disabled")
    if channel in ("X", "Threads"):
        return publish_browser(channel, text, live, secrets)
    if channel == "Discord":
        return publish_discord(text, live, secrets)
    return publish_linkedin(text, live, secrets)
