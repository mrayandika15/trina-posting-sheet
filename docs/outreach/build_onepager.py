"""Builds the one-page PDF attached to outreach emails, in English and Korean.

  python3 docs/outreach/build_onepager.py

Every claim comes from config/brief.md. The Gemini screenshot is cropped to the answer only (no sidebar, account name
or chat history). Printed with headless Google Chrome to docs/outreach/trina-ax-onepager-{en,ko}.pdf.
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
    },
}

CSS = """
@page{size:A4;margin:0}
*{box-sizing:border-box}
html,body{margin:0;background:#f6f2ea;color:#14110f;-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{font:10.5pt/1.5 -apple-system,"Helvetica Neue","Apple SD Gothic Neo","Noto Sans KR",sans-serif;width:210mm;height:297mm;padding:15mm 16mm 12mm;display:flex;flex-direction:column}
.brand{display:flex;align-items:center;gap:10px}
.brand b{font-size:15pt;letter-spacing:-.01em}
.brand span{color:#6b625a;font-size:10pt;margin-left:2px}
h1{font-size:24pt;line-height:1.08;letter-spacing:-.025em;margin:8mm 0 4mm;font-weight:800;max-width:150mm}
h1 em{font-style:normal;color:#e8521a}
.lede{font-size:12pt;color:#3b342e;margin:0;max-width:160mm}
.feats{display:grid;grid-template-columns:repeat(3,1fr);gap:4mm;margin:7mm 0 6mm}
.feat{background:#fffdf8;border:1px solid #e4dccd;border-radius:3mm;padding:4mm}
.feat b{display:block;font-size:10.5pt;margin-bottom:1.5mm}
.feat p{margin:0;color:#4a423b;font-size:9.5pt}
.feat i{display:block;width:6mm;height:1mm;background:#e8521a;border-radius:1mm;margin-bottom:3mm}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:7mm;flex:1;min-height:0}
h2{font-size:11.5pt;margin:0 0 2mm;letter-spacing:-.01em}
.cols p,.cols li{color:#3b342e;font-size:9.8pt;margin:0}
ul{margin:0;padding-left:4.5mm;display:grid;gap:1.2mm}
.block{margin-bottom:6mm}
.proof{background:#14110f;border-radius:3mm;padding:2.5mm;margin-top:3mm}
.proof img{display:block;width:100%;border-radius:1.6mm}
.cap{font-size:8.6pt;color:#6b625a;margin-top:2.5mm!important}
.offer{background:#14110f;color:#f6f2ea;border-radius:3mm;padding:5mm}
.offer h2{color:#ff7a45}
.offer li{color:#efe7da}
html[lang=ko] body{word-break:keep-all}
footer{margin-top:auto;padding-top:3mm;border-top:1px solid #d9cfbf;font-size:9pt;color:#6b625a;display:flex;justify-content:space-between}
"""


def page(lang: str, proof_uri: str) -> str:
    t = TEXT[lang]
    e = html.escape
    head, _, tail = t["h1"].partition(",")
    h1 = f"{e(head)},<em>{e(tail)}</em>" if tail else e(t["h1"])
    feats = "".join(f'<div class="feat"><i></i><b>{e(a)}</b><p>{e(b)}</p></div>' for a, b in t["features"])
    li = lambda xs: "".join(f"<li>{e(x)}</li>" for x in xs)  # noqa: E731
    return f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><title>Trina AX</title><style>{CSS}</style></head>
<body>
<div class="brand">{LOGO}<b>Trina AX</b><span>{e(t['by'])}</span></div>
<h1>{h1}</h1>
<p class="lede">{e(t['lede'])}</p>
<div class="feats">{feats}</div>
<div class="cols">
 <div>
  <div class="block"><h2>{e(t['who_h'])}</h2><p>{e(t['who'])}</p>
   <div class="proof"><img src="{proof_uri}" alt=""></div><p class="cap">{e(t['proof_cap'])}</p></div>
 </div>
 <div>
  <div class="block offer"><h2>{e(t['offer_h'])}</h2><ul>{li(t['offer'])}</ul></div>
  <div class="block"><h2>{e(t['price_h'])}</h2><ul>{li(t['price'])}</ul></div>
 </div>
</div>
<footer><span>{e(t['foot'])}</span></footer>
</body></html>"""


def main() -> None:
    proof = "data:image/jpeg;base64," + base64.b64encode((HERE / "gemini-treesoop.jpg").read_bytes()).decode()
    for lang in TEXT:
        src = HERE / f"onepager-{lang}.html"
        src.write_text(page(lang, proof))
        out = HERE / f"trina-ax-onepager-{lang}.pdf"
        with tempfile.TemporaryDirectory() as prof:
            subprocess.run([CHROME, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}", "--no-pdf-header-footer",
                            f"--print-to-pdf={out}", src.as_uri()], check=True, capture_output=True, timeout=120)
        print(out, out.stat().st_size)


if __name__ == "__main__":
    main()
