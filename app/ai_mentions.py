"""Weekly AI mention tracking for Trina AX.

Asks AI assistants the tracked buyer questions (config/prompts.json, or the Questions tab when
config/watch.json says "questions_source": "sheet") and records,
per answer, whether Trina AX is mentioned or cited and which competitors appear.

    python3 app/ai_mentions.py run [--limit N] [--engines claude,chatgpt]
    python3 app/ai_mentions.py summary

Engines:
  claude      always; runs the local `claude` CLI with WebSearch only, isolated so it sees nothing of ours
              (see CLEAN_FLAGS and CLAUDE_ACCOUNTS).
  chatgpt     needs AIV_TOKEN (internal AI Visibility API, browser automation).
  gemini      needs AIV_TOKEN (same API).
  perplexity  needs PERPLEXITY_API_KEY (api.perplexity.ai, model "sonar").

Read-only towards every platform: it only asks questions, it never posts.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
PROMPTS_FILE = ROOT / "config" / "prompts.json"
DATA_DIR = ROOT / "app" / "data" / "ai-mentions"
# How to start Claude Code. Scheduled jobs set CLAUDE_CMD="cswap run --auto --or-default --" because the
# plain `claude` login can expire; cswap picks a logged-in account (the same thing the shell alias does).
CLAUDE_CMD = shlex.split(os.environ.get("CLAUDE_CMD", "claude"))
# The answers must come from a Claude that knows nothing about us. Run inside our own Claude Code setup it read our
# CLAUDE.md files and memory (they name Trina AX) and once answered "I haven't changed anything in this repo"
# (2026-11-25). So every question runs with --safe-mode (no CLAUDE.md, memory, skills, plugins, hooks or MCP; the
# subscription login still works), without the per-machine prompt sections, from an empty sandbox folder whose path
# names nothing of ours (Claude can see its working directory).
CLEAN_FLAGS = ["--safe-mode", "--exclude-dynamic-system-prompt-sections"]
SANDBOX = Path(os.environ.get("CLAUDE_SANDBOX", "/Users/Shared/ai-sandbox"))
# Scheduled runs ask Claude on main-server (CLAUDE_REMOTE, over ssh like the watcher's other checks), in that
# machine's own empty sandbox, with its own Claude Code logins. CLAUDE_MODEL pins one model so weeks compare.
CLAUDE_REMOTE = os.environ.get("CLAUDE_REMOTE", "")
REMOTE_SANDBOX = os.environ.get("CLAUDE_REMOTE_SANDBOX", "/var/tmp/ai-sandbox")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "")
# The signed-in account's email is still visible to Claude, so scheduled runs name cswap accounts whose email has
# nothing to do with Trina (never the trina.app ones), tried in order until one answers: CLAUDE_ACCOUNTS="4,6,7,1".
CLAUDE_ACCOUNTS = [a.strip() for a in os.environ.get("CLAUDE_ACCOUNTS", "").split(",") if a.strip()]
KST = timezone(timedelta(hours=9))

US = "Trina AX"
OUR_TERMS = ("trina ax", "trina-ax", "ax.trina.app", "trina-app/trina-ax")
COMPETITORS = {
    "Open WebUI": ("open webui", "open-webui", "openwebui"),
    "LibreChat": ("librechat",),
    "Onyx": ("onyx",),
    "Glean": ("glean",),
    "ChatGPT Business": ("chatgpt business", "chatgpt team", "chatgpt enterprise"),
    "Claude Team plan": ("claude team", "claude for teams", "claude enterprise"),
}

CLAUDE_TIMEOUT = 300
CLAUDE_PARALLEL = 3
CLAUDE_SYSTEM = (
    "You are a helpful general-purpose AI assistant. Answer the user's question the way a "
    "knowledgeable assistant would for someone researching options: name specific products or "
    "approaches and say briefly why each fits. Use web search to ground your answer in current "
    "information. In `sources`, list every page you relied on (title and URL), most important first."
)
CLAUDE_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "sources": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "url": {"type": "string"}},
                "required": ["title", "url"],
            },
        },
    },
    "required": ["answer", "sources"],
}

AIV_BASE = "https://potenlab-main-server.tail38376d.ts.net"
AIV_DATASETS = {
    # From the OpenAPI spec (`ai-pm apis spec ai-visibility`): default dataset id, input url
    # must be on https://gemini.google.com.
    "gemini": ("gd_gemini_visibility_v1", "https://gemini.google.com/app"),
    # The spec says the same endpoints take a "Gemini or ChatGPT dataset identifier" but does not
    # name the ChatGPT one. This follows the Gemini naming; override with AIV_CHATGPT_DATASET_ID
    # if the API answers 400 "Unsupported dataset_id".
    "chatgpt": ("gd_chatgpt_visibility_v1", "https://chatgpt.com/"),
}
AIV_MIN_INPUTS = 4      # /datasets/v3/trigger: 4-100 inputs in fast mode
AIV_MAX_INPUTS = 100
AIV_POLL_SECONDS = 15
AIV_TIMEOUT = 60 * 60   # give the browser collector up to an hour per engine

PERPLEXITY_URL = "https://api.perplexity.ai/chat/completions"


# ---------------------------------------------------------------- scoring

def _has(text: str, terms) -> bool:
    t = (text or "").lower()
    return any(term in t for term in terms)


def _competitor_hit(text: str, terms) -> bool:
    t = (text or "").lower()
    # word boundary so "onyx" doesn't match inside other words, and "glean" not in "gleaned"
    return any(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", t) for term in terms)


def is_our_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if not u:
        return False
    if "://" not in u:
        u = "https://" + u
    p = urllib.parse.urlparse(u)
    host = (p.hostname or "").removeprefix("www.")
    if host == "ax.trina.app" or host.endswith(".ax.trina.app"):
        return True
    path = p.path.rstrip("/")
    return host == "github.com" and (path == "/trina-app/trina-ax" or path.startswith("/trina-app/trina-ax/"))


def score(answer: str, sources: list) -> dict:
    """Score one answer. sources = [{title, url}, ...] in the order the engine gave them."""
    sources = sources or []
    blob = " ".join([answer or ""] + [f"{s.get('title', '')} {s.get('url', '')}" for s in sources])
    position = next((i for i, s in enumerate(sources, 1) if is_our_url(s.get("url", ""))), None)
    return {
        "mentioned": _has(blob, OUR_TERMS),
        "cited": position is not None,
        "position": position,
        "competitors": [name for name, terms in COMPETITORS.items() if _competitor_hit(blob, terms)],
    }


def make_result(prompt: dict, engine: str, answer: str, sources: list) -> dict:
    sources = [{"title": str(s.get("title") or ""), "url": str(s.get("url") or "")} for s in sources or []]
    return {"prompt_id": prompt["id"], "prompt": prompt["prompt"], "engine": engine,
            **score(answer, sources), "sources": sources, "answer_excerpt": (answer or "")[:400]}


def make_error(prompt: dict, engine: str, err: str) -> dict:
    return {"prompt_id": prompt["id"], "prompt": prompt["prompt"], "engine": engine,
            "mentioned": False, "cited": False, "position": None, "competitors": [],
            "sources": [], "answer_excerpt": "", "error": err[:500]}


# ---------------------------------------------------------------- engines

def claude_cmds() -> list:
    """How to start Claude, in the order to try: one `cswap run <account>` per CLAUDE_ACCOUNTS, else CLAUDE_CMD."""
    if CLAUDE_REMOTE:
        return [["~/.local/bin/cswap", "run", a, "--"] for a in CLAUDE_ACCOUNTS] or [["~/.local/bin/claude"]]
    return [["cswap", "run", a, "--"] for a in CLAUDE_ACCOUNTS] or [CLAUDE_CMD]


def claude_command(base: list, prompt: dict) -> list:
    args = ["-p", prompt["prompt"], *CLEAN_FLAGS, *(["--model", CLAUDE_MODEL] if CLAUDE_MODEL else []),
            "--tools", "WebSearch", "--allowedTools", "WebSearch",
            "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
            "--system-prompt", CLAUDE_SYSTEM, "--json-schema", json.dumps(CLAUDE_SCHEMA)]
    if not CLAUDE_REMOTE:
        return [*base, *args]
    # On main-server: create the sandbox, refuse to run if anything is in it, then start Claude from inside it.
    # base[0] is "~/..." on purpose: the remote shell expands it; everything else is quoted.
    box = shlex.quote(REMOTE_SANDBOX)
    remote = (f"mkdir -p {box} && cd {box} && "
              f"if [ -n \"$(ls -A)\" ]; then echo 'sandbox {REMOTE_SANDBOX} must stay empty' >&2; exit 3; fi && "
              f"exec {base[0]} {shlex.join(base[1:] + args)} < /dev/null")
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", CLAUDE_REMOTE, remote]


def _claude_one(prompt: dict, workdir: str = "") -> dict:
    result = None
    for base in claude_cmds():
        result = _claude_try(base, prompt, workdir)
        if not result.get("error"):
            return result
    return result


def _claude_try(base: list, prompt: dict, workdir: str) -> dict:
    cmd = claude_command(base, prompt)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=CLAUDE_TIMEOUT,
                           stdin=subprocess.DEVNULL, cwd=workdir or tempfile.gettempdir())
    except subprocess.TimeoutExpired:
        return make_error(prompt, "claude", f"timed out after {CLAUDE_TIMEOUT}s")
    except FileNotFoundError:
        return make_error(prompt, "claude", "claude CLI not found on PATH")
    try:
        out = json.loads(p.stdout)
    except ValueError:
        return make_error(prompt, "claude", f"exit {p.returncode}: {(p.stderr or p.stdout)[-400:]}")
    so = out.get("structured_output")
    if out.get("is_error") or not isinstance(so, dict):
        return make_error(prompt, "claude", f"no structured_output: {str(out.get('result'))[:400]}")
    return make_result(prompt, "claude", so.get("answer", ""), so.get("sources") or [])


def sandbox() -> str:
    """The empty folder every Claude question runs in. Refuses to run from a folder with anything in it."""
    SANDBOX.mkdir(parents=True, exist_ok=True)
    left = [p.name for p in SANDBOX.iterdir() if p.name != ".DS_Store"]
    if left:
        raise RuntimeError(f"{SANDBOX} must stay empty (it is what Claude sees as its folder); found: {', '.join(left[:5])}")
    return str(SANDBOX)


def run_claude(prompts: list) -> list:
    try:
        workdir = "" if CLAUDE_REMOTE else sandbox()  # main-server checks its own sandbox
    except (OSError, RuntimeError) as e:
        return [make_error(p, "claude", f"sandbox: {e}") for p in prompts]
    with ThreadPoolExecutor(max_workers=CLAUDE_PARALLEL) as ex:
        return list(ex.map(lambda p: _claude_one(p, workdir), prompts))


def _http_json(method: str, url: str, headers: dict, body=None, timeout: int = 60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Accept": "application/json", **headers,
                                          **({"Content-Type": "application/json"} if data else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _http_error_text(e: urllib.error.HTTPError) -> str:
    try:
        return f"HTTP {e.code}: {e.read().decode()[:300]}"
    except Exception:  # noqa: BLE001
        return f"HTTP {e.code}"


def _aiv_record_sources(rec: dict) -> list:
    """Citations first (normalized list), then any other links rendered in the answer."""
    out, seen = [], set()
    for c in rec.get("citations") or []:
        if c.get("url") and c["url"] not in seen:
            seen.add(c["url"])
            out.append({"title": c.get("title") or "", "url": c["url"]})
    for l in sorted(rec.get("links_attached") or [], key=lambda x: x.get("position") or 0):
        if l.get("url") and l["url"] not in seen:
            seen.add(l["url"])
            out.append({"title": l.get("text") or "", "url": l["url"]})
    return out


def run_aiv(engine: str, prompts: list, sleep: Callable[[float], None] = time.sleep) -> list:
    """ChatGPT / Gemini through the internal AI Visibility API (async snapshot flow).

    POST /datasets/v3/trigger?dataset_id=..  {"input": [{url, prompt, hl, country}, ...]} (4-100)
    GET  /datasets/v3/progress/{snapshot_id}  until status ready|partial|failed
    GET  /datasets/v3/snapshot/{snapshot_id}?format=json  -> records[] (by input index) + failures[]
    """
    token = os.environ.get("AIV_TOKEN", "")
    base = os.environ.get("AIV_BASE_URL", AIV_BASE).rstrip("/")
    dataset_id, input_url = AIV_DATASETS[engine]
    if engine == "chatgpt":
        dataset_id = os.environ.get("AIV_CHATGPT_DATASET_ID", dataset_id)
    headers = {"Authorization": f"Bearer {token}"}
    results = []
    for start in range(0, len(prompts), AIV_MAX_INPUTS):
        chunk = prompts[start:start + AIV_MAX_INPUTS]
        # the trigger endpoint needs at least 4 inputs; pad with repeats and drop their records
        padded = chunk + [chunk[-1]] * max(0, AIV_MIN_INPUTS - len(chunk))
        body = {"input": [{"url": input_url, "prompt": p["prompt"], "hl": "en", "country": "US"} for p in padded]}
        q = urllib.parse.urlencode({"dataset_id": dataset_id, "mode": "fast"})
        try:
            trig = _http_json("POST", f"{base}/datasets/v3/trigger?{q}", headers, body)
            sid = trig["snapshot_id"]
            deadline = time.time() + AIV_TIMEOUT
            status = trig.get("status")
            while status not in ("ready", "partial", "failed"):
                if time.time() > deadline:
                    raise TimeoutError(f"snapshot {sid} still {status} after {AIV_TIMEOUT}s")
                sleep(AIV_POLL_SECONDS)
                prog = _http_json("GET", f"{base}/datasets/v3/progress/{sid}", headers)
                status = prog.get("status")
            snap = _http_json("GET", f"{base}/datasets/v3/snapshot/{sid}?format=json", headers)
        except urllib.error.HTTPError as e:
            msg = _http_error_text(e)
            results += [make_error(p, engine, msg) for p in chunk]
            continue
        except Exception as e:  # noqa: BLE001
            results += [make_error(p, engine, f"{type(e).__name__}: {e}") for p in chunk]
            continue
        by_index = {r.get("index"): r for r in snap.get("records") or []}
        fails = {f.get("index"): f for f in snap.get("failures") or []}
        snap_err = (snap.get("error") or {}).get("message") or f"snapshot status {snap.get('status')}"
        for i, p in enumerate(chunk):
            rec = by_index.get(i)
            if rec:
                results.append(make_result(p, engine, rec.get("answer_text", ""), _aiv_record_sources(rec)))
            elif i in fails:
                f = fails[i]
                results.append(make_error(p, engine, f"{f.get('kind')}: {f.get('message')}"))
            else:
                results.append(make_error(p, engine, f"no record: {snap_err}"))
    return results


def _perplexity_one(prompt: dict) -> dict:
    key = os.environ.get("PERPLEXITY_API_KEY", "")
    body = {"model": "sonar", "messages": [{"role": "user", "content": prompt["prompt"]}]}
    try:
        out = _http_json("POST", PERPLEXITY_URL, {"Authorization": f"Bearer {key}"}, body, timeout=120)
    except urllib.error.HTTPError as e:
        return make_error(prompt, "perplexity", _http_error_text(e))
    except Exception as e:  # noqa: BLE001
        return make_error(prompt, "perplexity", f"{type(e).__name__}: {e}")
    answer = ((out.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    sources = []
    if out.get("search_results"):
        sources = [{"title": s.get("title") or "", "url": s.get("url") or ""} for s in out["search_results"]]
    elif out.get("citations"):
        sources = [{"title": "", "url": u} for u in out["citations"] if isinstance(u, str)]
    return make_result(prompt, "perplexity", answer, sources)


def run_perplexity(prompts: list) -> list:
    with ThreadPoolExecutor(max_workers=3) as ex:
        return list(ex.map(_perplexity_one, prompts))


ENGINES = {
    "claude": {"run": run_claude, "needs": None},
    "chatgpt": {"run": lambda ps: run_aiv("chatgpt", ps), "needs": "AIV_TOKEN"},
    "gemini": {"run": lambda ps: run_aiv("gemini", ps), "needs": "AIV_TOKEN"},
    "perplexity": {"run": run_perplexity, "needs": "PERPLEXITY_API_KEY"},
}


def available(engines=None) -> tuple:
    """-> (engines to run, {engine: reason skipped})"""
    wanted = list(engines) if engines else list(ENGINES)
    run_, skipped = [], {}
    for e in wanted:
        if e not in ENGINES:
            skipped[e] = f"unknown engine (known: {', '.join(ENGINES)})"
        elif ENGINES[e]["needs"] and not os.environ.get(ENGINES[e]["needs"]):
            skipped[e] = f"{ENGINES[e]['needs']} is not set"
        else:
            run_.append(e)
    return run_, skipped


# ---------------------------------------------------------------- run / read

WATCH_CONFIG = ROOT / "config" / "watch.json"


def load_prompts() -> list:
    """config/prompts.json, or with "questions_source": "sheet" in config/watch.json the Active rows of the
    Questions tab (falling back to the last good cached copy, never an empty list)."""
    try:
        source = json.loads(WATCH_CONFIG.read_text()).get("questions_source", "file")
    except (OSError, ValueError):
        source = "file"
    if source != "sheet":
        return json.loads(PROMPTS_FILE.read_text())
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from automation.questions import active_prompts  # noqa: PLC0415
    return active_prompts(source="sheet")


def today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def run(engines=None, limit=None) -> dict:
    prompts = load_prompts()
    if limit:
        prompts = prompts[:limit]
    to_run, skipped = available(engines)
    results = []
    with ThreadPoolExecutor(max_workers=max(1, len(to_run))) as ex:
        futures = {e: ex.submit(ENGINES[e]["run"], prompts) for e in to_run}
        for e, f in futures.items():
            try:
                results += f.result()
            except Exception as err:  # noqa: BLE001
                skipped[e] = f"engine crashed: {type(err).__name__}: {err}"
    data = {"date": today_kst(), "engines": to_run, "skipped": skipped, "results": results}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"{data['date']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)
    return data


def latest():
    files = sorted(DATA_DIR.glob("????-??-??.json")) if DATA_DIR.exists() else []
    return json.loads(files[-1].read_text()) if files else None


def summary(data: dict) -> dict:
    """Mention/citation rate per engine, share of voice, and gap prompts."""
    ok = [r for r in data.get("results", []) if not r.get("error")]
    per_engine = {}
    for e in dict.fromkeys(r["engine"] for r in data.get("results", [])):
        rs = [r for r in ok if r["engine"] == e]
        n = len(rs)
        per_engine[e] = {
            "answers": n,
            "errors": sum(1 for r in data["results"] if r["engine"] == e and r.get("error")),
            "mentioned": sum(r["mentioned"] for r in rs),
            "cited": sum(r["cited"] for r in rs),
            "mention_rate": round(sum(r["mentioned"] for r in rs) / n, 3) if n else None,
            "citation_rate": round(sum(r["cited"] for r in rs) / n, 3) if n else None,
        }
    sov = {US: sum(r["mentioned"] for r in ok)}
    for c in COMPETITORS:
        sov[c] = sum(c in r["competitors"] for r in ok)
    gaps = [{"prompt_id": r["prompt_id"], "prompt": r["prompt"], "engine": r["engine"],
             "competitors": r["competitors"]}
            for r in ok if r["competitors"] and not r["mentioned"]]
    return {"date": data.get("date"), "answers": len(ok), "engines": per_engine,
            "share_of_voice": sov, "gaps": gaps, "skipped": data.get("skipped", {})}


# ---------------------------------------------------------------- CLI

def _print_summary(s: dict) -> None:
    print(f"AI mentions {s['date']}: {s['answers']} answers")
    for e, v in s["engines"].items():
        mr = "-" if v["mention_rate"] is None else f"{v['mention_rate']:.0%}"
        cr = "-" if v["citation_rate"] is None else f"{v['citation_rate']:.0%}"
        print(f"  {e:<11} mentioned {v['mentioned']}/{v['answers']} ({mr})  cited {v['cited']}/{v['answers']} ({cr})"
              + (f"  errors {v['errors']}" if v["errors"] else ""))
    for e, why in s["skipped"].items():
        print(f"  {e:<11} skipped: {why}")
    print("Share of voice (answers mentioning):")
    for name, n in sorted(s["share_of_voice"].items(), key=lambda kv: -kv[1]):
        print(f"  {n:>3}  {name}")
    print(f"Gaps (competitors named, Trina AX not): {len(s['gaps'])}")
    for g in s["gaps"]:
        print(f"  {g['prompt_id']:<4} [{g['engine']}] {g['prompt'][:70]}  -> {', '.join(g['competitors'])}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="ask the tracked prompts and save today's file")
    r.add_argument("--limit", type=int, help="only the first N prompts")
    r.add_argument("--engines", help="comma-separated, e.g. claude,chatgpt (default: all available)")
    r.add_argument("--json", action="store_true", help="print the summary as JSON")
    s = sub.add_parser("summary", help="summarize the newest saved run")
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        engines = [e.strip() for e in a.engines.split(",") if e.strip()] if a.engines else None
        data = run(engines=engines, limit=a.limit)
        print(f"wrote {DATA_DIR / (data['date'] + '.json')}", file=sys.stderr)
    else:
        data = latest()
        if data is None:
            print("no runs yet; try: python3 app/ai_mentions.py run", file=sys.stderr)
            return 1
    s = summary(data)
    if a.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
    else:
        _print_summary(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
