"""Builds the one-page PDF attached to outreach emails, in English and Korean.

  python3 docs/outreach/build_onepager.py

Every claim comes from config/brief.md. The Gemini proof is two crops of docs/evidence (the question and the
Treesoop row), never the sidebar, account name or chat history. Printed with headless Google Chrome to docs/outreach/trina-ax-onepager-{en,ko}.pdf.
"""
from __future__ import annotations

import base64
import html
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
LOGO = ('<svg viewBox="0 0 32 32" width="44" height="44" aria-hidden="true"><rect width="32" height="32" rx="7.2" fill="#fbf9f4"/>'
        '<rect x=".25" y=".25" width="31.5" height="31.5" rx="6.95" fill="none" stroke="#14110f" stroke-opacity=".12" stroke-width=".5"/>'
        '<g transform="translate(16 16) scale(0.78) translate(-16 -16)"><g fill="#14110f">'
        '<path d="M29.472 11.25L20.503 13.85L20.503 23.35L29.472 20.75Z"/><path d="M11.497 13.85L2.528 11.25L2.528 20.75L11.497 23.35Z"/>'
        '<path d="M16 19.028L11.497 13.85L11.497 23.35L16 28.528Z"/><path d="M20.503 13.85L16 19.028L16 28.528L20.503 23.35Z"/></g>'
        '<path d="M16 19.028L11.497 13.85L2.528 11.25L11.497 8.65L16 3.472L20.503 8.65L29.472 11.25L20.503 13.85Z" fill="#ff5b1f" '
        'stroke="#fbf9f4" stroke-width="1.2" stroke-linejoin="round"/></g></svg>')

TEXT = {
    "en": {
        "by": "by Treesoop",
        "h1": "One AI setup for the whole team, on your own server.",
        "lede": "Trina AX is an open-source server that one person sets up for the whole team. Everyone's AI "
                "(Claude Code or Codex underneath) starts from the team's shared files, skills and tools.",
        "features": [
            ("Checked as the person who asked", "Every file the AI opens is checked with the permissions of whoever "
                                                "asked. Finance files stay with finance."),
            ("One AI account for the team", "Connect a Claude or OpenAI API key once. Set token limits per person, "
                                            "group or team."),
            ("Where your team already works", "Apps for Mac, Windows, Linux, iPhone, Android and the browser. Ask in "
                                              "Slack. Connect Notion, Linear, Figma or any MCP server."),
        ],
        "price_h": "Price and license",
        "price": ["AGPL-3.0. Self-host free, no seat limit (Linux, Docker or an office Mac).",
                  "Hosted by us: 14-day free trial, then $50, $100 or $200 a month."],
        "who_h": "Who we are",
        "who": "Treesoop is a Korean software agency that builds AI agents for companies and helps them adopt AI. "
               "For about two years we helped teams bring in Claude. Trina AX is what we built from that work.",
        "proof_cap": "Asked to recommend companies that build enterprise AI agents (2026-12-01), Gemini lists Treesoop "
                     "among Korea's AX and AI agent studios and cites Treesoop as a source.",
        "offer_h": "What we offer you",
        "offer": ["A post about you or your product on the Treesoop blog.",
                  "An introduction to Treesoop's clients where your product fits.",
                  "For AI workspace companies: a feature on the Treesoop or Trina AX blog."],
        "foot": "ax.trina.app · github.com/trina-app/trina-ax · treesoop.com/blog · contact@trina.app",
        "dia": {"server": "Your Trina AX server", "files": "Shared files", "skills": "Skills", "tools": "Tools · MCP",
                "people": [("Sales", "Claude Code"), ("Dev", "Codex"), ("Design", "Claude Code"), ("Finance", "Claude Code")],
                "lock": "Finance files: finance only"},
        "proof_h": "Gemini recommends Treesoop",
        "offer_k": "In return for a mention",
        "cta": "Reply to the email and we'll take it from there.",
    },
    "ko": {
        "by": "트리숲(Treesoop)",
        "h1": "팀 전체가 같이 쓰는 AI, 우리 회사 서버에서.",
        "lede": "Trina AX는 한 사람이 설치하면 팀 전체가 쓰는 오픈소스 서버입니다. 모든 팀원의 AI(Claude Code 또는 Codex)가 "
                "팀이 함께 쓰는 파일, 스킬, 도구에서 바로 시작합니다.",
        "features": [
            ("물어본 사람의 권한으로 확인", "AI가 여는 파일은 질문한 사람의 권한으로 하나하나 확인합니다. 재무 파일은 재무팀만 봅니다."),
            ("팀에 AI 계정 하나", "Claude 또는 OpenAI API 키를 한 번 연결하면 됩니다. 토큰 한도는 사람, 그룹, 팀 단위로 정할 수 있습니다."),
            ("팀이 일하는 곳 어디서나", "Mac, Windows, Linux, iPhone, Android 앱과 브라우저에서 씁니다. Slack에서 물어볼 수 있고, "
                                  "Notion, Linear, Figma나 다른 MCP 서버도 연결됩니다."),
        ],
        "price_h": "가격과 라이선스",
        "price": ["AGPL-3.0. 직접 설치하면 무료이고 인원 제한이 없습니다(Linux, Docker, 사무실 Mac).",
                  "트리숲 호스팅: 14일 무료 체험 후 월 50, 100, 200달러 요금제."],
        "who_h": "저희는",
        "who": "트리숲은 기업용 AI 에이전트를 만들고 기업의 AI 도입(AX)을 돕는 한국 소프트웨어 회사입니다. 약 2년 동안 여러 팀에 "
               "Claude 도입을 도왔고, 그 경험으로 Trina AX를 만들었습니다.",
        "proof_cap": "2026년 12월 1일 Gemini에 \"기업용 AI 에이전트 개발 업체 추천\"을 물었을 때, Gemini가 트리숲을 국내 AX·에이전트 "
                     "전문 스튜디오로 소개하고 출처로 인용했습니다.",
        "offer_h": "제안드리는 것",
        "offer": ["트리숲 블로그에 귀사나 귀사 제품을 소개하는 글을 씁니다.",
                  "귀사 제품이 맞는 트리숲 고객사에 소개해 드립니다.",
                  "AI 워크스페이스 회사라면 트리숲 또는 Trina AX 블로그에 제품을 소개합니다."],
        "foot": "ax.trina.app · github.com/trina-app/trina-ax · treesoop.com/blog · contact@trina.app",
        "dia": {"server": "우리 회사 Trina AX 서버", "files": "공유 파일", "skills": "스킬", "tools": "도구 · MCP",
                "people": [("영업", "Claude Code"), ("개발", "Codex"), ("디자인", "Claude Code"), ("재무", "Claude Code")],
                "lock": "재무 파일은 재무팀만"},
        "proof_h": "Gemini가 추천한 트리숲",
        "offer_k": "Trina AX를 소개해 주시면",
        "cta": "메일에 답장 주시면 바로 진행하겠습니다.",
    },
}

CSS = """
@page{size:A4;margin:0}
*{box-sizing:border-box}
html,body{margin:0;-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{font:10pt/1.5 -apple-system,"Helvetica Neue","Apple SD Gothic Neo","Noto Sans KR",sans-serif;width:210mm;height:297mm;background:#f6f2ea;color:#14110f;display:flex;flex-direction:column}
html[lang=ko] body{word-break:keep-all}
.hero{flex:none;background:#14110f;color:#f6f2ea;padding:10mm 16mm 6mm;position:relative;overflow:hidden}
.hero::after{content:"";position:absolute;right:-30mm;top:-40mm;width:120mm;height:120mm;border-radius:50%;background:radial-gradient(circle,rgba(232,82,26,.28),rgba(232,82,26,0) 65%)}
.brand{display:flex;align-items:center;gap:9px;position:relative;z-index:1}
.brand b{font-size:14pt;letter-spacing:-.01em}
.brand span{color:#a99f94;font-size:9.5pt}
h1{font-size:25pt;line-height:1.05;letter-spacing:-.03em;margin:6mm 0 2.5mm;font-weight:800;max-width:165mm;position:relative;z-index:1}
h1 em{font-style:normal;color:#ff6a2b}
.lede{font-size:10.5pt;color:#d9d1c6;margin:0;max-width:165mm;position:relative;z-index:1}
.dia{display:block;width:88%;height:auto;margin:4mm auto 0;position:relative;z-index:1}
.main{padding:6mm 16mm 0;flex:1;display:flex;flex-direction:column}
.feats{display:grid;grid-template-columns:repeat(3,1fr);gap:7mm}
.feat{border-top:2px solid #14110f;padding-top:3mm}
.feat b{display:block;font-size:10.5pt;margin-bottom:1.2mm;letter-spacing:-.01em}
.feat p{margin:0;color:#4a423b;font-size:9.2pt}
.row{display:grid;grid-template-columns:1.15fr 1fr;gap:6mm;margin-top:6mm}
.proof{background:#14110f;border-radius:3.5mm;padding:4.5mm;color:#f6f2ea}
.k{font-size:8pt;letter-spacing:.14em;text-transform:uppercase;color:#ff6a2b;font-weight:700;margin:0 0 2.5mm}
html[lang=ko] .k{letter-spacing:.04em}
.proof h2{font-size:13pt;margin:0 0 3mm;letter-spacing:-.02em}
.proof img{display:block;width:100%;border-radius:2mm}
.proof .q{width:66%;margin:0 0 2mm auto}
.proof .r{width:82%}
.cap{font-size:8.4pt;color:#a99f94;margin:3mm 0 0}
.who{font-size:9pt;color:#d9d1c6;margin:0 0 3mm}
.offer{background:#e8521a;color:#fff;border-radius:3.5mm;padding:5mm;display:flex;flex-direction:column}
.offer .k{color:#ffd9c7}
.offer h2{font-size:14pt;line-height:1.15;margin:0 0 3.5mm;letter-spacing:-.02em}
.offer ul{list-style:none;margin:0;padding:0;display:grid;gap:2.5mm}
.offer li{font-size:9.8pt;padding-left:5mm;position:relative;line-height:1.4}
.offer li::before{content:"";position:absolute;left:0;top:1.6mm;width:2.2mm;height:2.2mm;border-radius:50%;background:#fff}
.offer .cta{margin-top:auto;padding-top:4mm;font-weight:700;font-size:9.8pt}
.price{display:grid;grid-template-columns:auto 1fr;gap:2mm 6mm;margin-top:5mm;padding-top:3mm;border-top:1px solid #d9cfbf}
.price b{font-size:10pt}
.price ul{margin:0;padding:0;list-style:none;display:grid;gap:1mm;color:#3b342e;font-size:9.2pt}
footer{margin-top:auto;padding:3mm 16mm 7mm;font-size:8.8pt;color:#6b625a}
footer span{color:#14110f;font-weight:600}
"""


def diagram(d: dict) -> str:
    """The team around one server: each person's AI reaches the shared files, skills and tools through it."""
    e = html.escape
    W, H = 178, 54
    cx, cy, sw, sh = W / 2, 22, 64, 38
    people = d["people"]
    spots = [(4, 2), (4, 24), (W - 40, 2), (W - 40, 24)]
    out = [f'<svg class="dia" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" font-family="-apple-system,Helvetica Neue,Apple SD Gothic Neo,sans-serif">']
    for i, (x, y) in enumerate(spots):
        left = x < cx
        x1 = x + 36 if left else x
        x2 = cx - sw / 2 if left else cx + sw / 2
        fin = i == len(spots) - 1
        out.append(f'<path d="M{x1} {y + 10} C{(x1 + x2) / 2} {y + 10} {(x1 + x2) / 2} {cy} {x2} {cy}" fill="none" '
                   f'stroke="{"#ff6a2b" if fin else "#6b625a"}" stroke-width=".5" stroke-dasharray="{"" if fin else "1.2 1"}"/>')
    for i, ((x, y), (who, ai)) in enumerate(zip(spots, people)):
        out.append(f'<rect x="{x}" y="{y}" width="36" height="20" rx="2.5" fill="#221d19" stroke="#3a322c" stroke-width=".35"/>'
                   f'<circle cx="{x + 6}" cy="{y + 10}" r="3.2" fill="#f6f2ea"/>'
                   f'<text x="{x + 11.5}" y="{y + 8.6}" font-size="3.6" font-weight="700" fill="#f6f2ea">{e(who)}</text>'
                   f'<text x="{x + 11.5}" y="{y + 13.6}" font-size="2.8" fill="#a99f94">{e(ai)}</text>')
    out.append(f'<rect x="{cx - sw / 2}" y="{cy - sh / 2}" width="{sw}" height="{sh}" rx="3.5" fill="#f6f2ea"/>'
               f'<text x="{cx}" y="{cy - sh / 2 + 7.5}" font-size="3.8" font-weight="800" text-anchor="middle" fill="#14110f">{e(d["server"])}</text>')
    chips = [d["files"], d["skills"], d["tools"]]
    for j, c in enumerate(chips):
        y = cy - sh / 2 + 12 + j * 8.6
        out.append(f'<rect x="{cx - sw / 2 + 6}" y="{y}" width="{sw - 12}" height="6.6" rx="1.6" fill="#ebe3d6"/>'
                   f'<rect x="{cx - sw / 2 + 8.5}" y="{y + 2.2}" width="2.2" height="2.2" rx=".5" fill="#e8521a"/>'
                   f'<text x="{cx - sw / 2 + 13}" y="{y + 4.5}" font-size="3" fill="#14110f">{e(c)}</text>')
    lx, ly = W - 50, spots[3][1] + 22
    out.append(f'<rect x="{lx}" y="{ly}" width="48" height="6.4" rx="3.2" fill="#ff6a2b"/>'
               f'<path d="M{lx + 3.6} {ly + 2.6} v-.8 a1.2 1.2 0 0 1 2.4 0 v.8" fill="none" stroke="#14110f" stroke-width=".45"/>'
               f'<rect x="{lx + 3}" y="{ly + 2.6}" width="3.6" height="2.4" rx=".4" fill="#14110f"/>'
               f'<text x="{lx + 8.6}" y="{ly + 4.4}" font-size="2.8" font-weight="700" fill="#14110f">{e(d["lock"])}</text>')
    out.append("</svg>")
    return "".join(out)


def page(lang: str, q_uri: str, row_uri: str) -> str:
    t = TEXT[lang]
    e = html.escape
    head, _, tail = t["h1"].partition(",")
    h1 = f"{e(head)},<br><em>{e(tail.strip())}</em>" if tail else e(t["h1"])
    feats = "".join(f'<div class="feat"><b>{e(a)}</b><p>{e(b)}</p></div>' for a, b in t["features"])
    li = lambda xs: "".join(f"<li>{e(x)}</li>" for x in xs)  # noqa: E731
    return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><title>Trina AX</title><style>{CSS}</style></head>
<body>
<section class="hero">
 <div class="brand">{LOGO}<b>Trina AX</b><span>{e(t['by'])}</span></div>
 <h1>{h1}</h1>
 <p class="lede">{e(t['lede'])}</p>
 {diagram(t['dia'])}
</section>
<section class="main">
 <div class="feats">{feats}</div>
 <div class="row">
  <div class="proof"><p class="k">{e(t['who_h'])}</p><h2>{e(t['proof_h'])}</h2><p class="who">{e(t['who'])}</p>
   <img class="q" src="{q_uri}" alt=""><img class="r" src="{row_uri}" alt=""><p class="cap">{e(t['proof_cap'])}</p></div>
  <div class="offer"><p class="k">{e(t['offer_k'])}</p><h2>{e(t['offer_h'])}</h2><ul>{li(t['offer'])}</ul><p class="cta">{e(t['cta'])}</p></div>
 </div>
 <div class="price"><b>{e(t['price_h'])}</b><ul>{li(t['price'])}</ul></div>
</section>
<footer><span>Trina AX · Treesoop</span> &nbsp; {e(t['foot'])}</footer>
</body></html>"""


def main() -> None:
    uri = lambda f: "data:image/png;base64," + base64.b64encode((HERE / f).read_bytes()).decode()  # noqa: E731
    for lang in TEXT:
        src = HERE / f"onepager-{lang}.html"
        src.write_text(page(lang, uri("proof-question.png"), uri("proof-row.png")))
        out = HERE / f"trina-ax-onepager-{lang}.pdf"
        with tempfile.TemporaryDirectory() as prof:
            subprocess.run([CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}", "--no-pdf-header-footer",
                            f"--print-to-pdf={out}", src.as_uri()], check=True, capture_output=True, timeout=120)
        print(out, out.stat().st_size)


if __name__ == "__main__":
    main()
