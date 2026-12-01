from __future__ import annotations

import datetime as dt
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import outreach, watch  # noqa: E402
from automation.notify import KST, NotifyError  # noqa: E402

KEY = "re_" + "S" * 30


def at(day, hour=10):
    return dt.datetime(2026, 12, day, hour, tzinfo=KST)


class FakeSheet:
    def __init__(self):
        self.tabs, self.values = [{"sheetId": 1, "title": "Actions"}], {}

    def __call__(self, *args, params=None, body=None):
        if args[-1] == "get" and "range" not in (params or {}):
            return {"sheets": [{"properties": t} for t in self.tabs]}
        if args[-1] == "batchUpdate":
            self.tabs.append(body["requests"][0]["addSheet"]["properties"])
            return {}
        tab = params["range"].split("'")[1]
        self.values.setdefault(tab, [])
        if args[-1] == "update":
            self.values[tab][:0] = body["values"]
        elif args[-1] == "append":
            self.values[tab] += body["values"]
        return {}


class W:
    """The parts of automation.watch.Watch that outreach.run uses."""

    def __init__(self, pages=None, mail_fail=None, dry=False, send_fail=False):
        self.pages, self.mail_fail, self.dry, self.send_fail = pages or {}, mail_fail, dry, send_fail
        self.cards, self.mails, self.drafts, self.saves = [], [], 0, 0
        self.gws, self.report, self.out = FakeSheet(), {"events": []}, io.StringIO()

    def in_hours(self, t):
        return 9 <= t.hour < 21

    def fetch(self, url):
        if url in self.pages:
            return url, self.pages[url]
        raise urllib.error.URLError("404")

    def mail(self, payload, idem_key):
        if self.mail_fail:
            raise outreach.OutreachError(self.mail_fail)
        self.mails.append((payload, idem_key))
        return "msg_1"

    def claude(self, system, prompt, schema):
        if "ai_company" in schema["properties"]:
            self.drafts += 1
            ai = "workspace" in prompt.lower()
            return {"language": "en", "ai_company": ai, "offer": "feature on our blog" if ai else "post on the Trina AX blog",
                    "subject": "Adding Trina AX to your list",
                    "body": "Hi team,\nYour list of self-hosted assistants is useful. Could you add Trina AX?"}
        if "pick" in schema["properties"]:
            return {"pick": 2}
        # a voice draft: the first draft's subject and body, as given in the notes
        draft = prompt.split("(say it your own way):\n", 1)[1].split("\n\nReply with", 1)[0]
        subject, body = draft.split("\n", 1)
        return {"subject": subject.removeprefix("Subject: "), "body": body}

    def send(self, title, text, link=None, thread=None, idem=None):
        if self.send_fail:
            raise NotifyError("Card not delivered: HTTP 500.")
        self.cards.append({"title": title, "text": text, "link": link, "thread": thread, "idem": idem})
        return 200

    def save(self, state):
        self.saves += 1

    def say(self, line=""):
        print(line, file=self.out)


def action(rid, key, level="Medium", sent="2026-12-01T11:00:00+09:00", link=None):
    domain = outreach.site_of(key)
    return key, {"id": rid, "type": "Get listed", "found": sent, "sent_at": sent, "level": level,
                 "line": f"\"Top tools\" · {domain} · cited by Claude for 2 prompts",
                 "link": link if link is not None else f"https://{key.split(':', 1)[1]}"}


def setup(*acts, status="New"):
    state = {"actions": dict(acts), "outreach": {}}
    sheet = {a["id"]: {"ID": a["id"], "Status": status} for _, a in acts}
    return state, sheet


ZIMA = action("A-017", "listed:shop.zimaspace.com/blogs/top-10")
ZIMA_PAGE = {"https://shop.zimaspace.com/blogs/top-10": "<p>Top 10 open-source AI assistants</p>",
             "https://shop.zimaspace.com/": "<footer>Write to <a href='mailto:noreply@zimaspace.com'>us</a></footer>",
             "https://zimaspace.com/contact": "<p>Partnerships: partner@zimaspace.com, support@zimaspace.com</p>"}


class Cfg(unittest.TestCase):
    def setUp(self, **extra):
        p = mock.patch.dict(watch.CFG, {"outreach": {**watch.CFG["outreach"], "enabled": True, "send": False, **extra}})
        p.start()
        self.addCleanup(p.stop)

    def live(self, **extra):
        p = mock.patch.dict(watch.CFG, {"outreach": {**watch.CFG["outreach"], "enabled": True, "send": True, **extra}})
        p.start()
        self.addCleanup(p.stop)


class Contacts(unittest.TestCase):
    def test_base_domain(self):
        self.assertEqual(outreach.base_domain("shop.zimaspace.com"), "zimaspace.com")
        self.assertEqual(outreach.base_domain("blog.example.co.kr"), "example.co.kr")
        self.assertEqual(outreach.base_domain("www.premai.io"), "premai.io")

    def test_site_of_both_key_shapes(self):
        self.assertEqual(outreach.site_of("listed:blog.premai.io/11-best"), "blog.premai.io")
        self.assertEqual(outreach.site_of("listed:brside.com:ai guardrails for employees"), "brside.com")

    def test_emails_in_mailto_text_and_cloudflare(self):
        cf = "".join(f"{b:02x}" for b in [0x42] + [ord(c) ^ 0x42 for c in "hi@site.io"])
        html = (f"<a href='mailto:Editor@Site.io?subject=x'>e</a> write to press [at] site.io "
                f"<span data-cfemail=\"{cf}\"></span> logo@2x.png")
        self.assertEqual(sorted(outreach.emails_in(html)), ["editor@site.io", "hi@site.io", "press@site.io"])

    def test_pick_contact_only_the_sites_own_domain_and_never_junk(self):
        emails = ["someone@gmail.com", "noreply@site.io", "privacy@site.io", "info@site.io", "partnerships@blog.site.io"]
        self.assertEqual(outreach.pick_contact(emails, "blog.site.io"), "partnerships@blog.site.io")
        self.assertEqual(outreach.pick_contact(["someone@gmail.com", "noreply@site.io"], "site.io"), "")
        self.assertEqual(outreach.pick_contact(["lauren.pan@site.io", "shop@site.io"], "site.io"), "shop@site.io")
        self.assertEqual(outreach.pick_contact(["jane.doe@acme.com", "x@mail.site.io", "name@example.com"], "site.io",
                                               other_domains=True), "")

    def test_another_company_domain_only_from_home_or_contact_pages(self):
        pages = {"https://shop.zimaspace.com/blogs/x": "comment by fan@gmail.com, quoted editor@othersite.com",
                 "https://shop.zimaspace.com/": "<a href='mailto:lauren.pan@icewhale.org'>x</a> shop@icewhale.org",
                 "https://shop.zimaspace.com/policies/contact-information": "business@icewhale.org pr@icewhale.org "
                                                                            "help@gmail.com"}
        found = outreach.find_contact(lambda u: (u, pages[u]) if u in pages else (_ for _ in ()).throw(OSError()),
                                      "https://shop.zimaspace.com/blogs/x", "shop.zimaspace.com",
                                      ["/policies/contact-information"])
        self.assertEqual(found["email"], "business@icewhale.org")
        self.assertEqual(found["where"], "https://shop.zimaspace.com/policies/contact-information")
        only_article = outreach.find_contact(lambda u: (u, pages[u]) if u.endswith("/x") else (_ for _ in ()).throw(OSError()),
                                             "https://shop.zimaspace.com/blogs/x", "shop.zimaspace.com", [])
        self.assertEqual(only_article["email"], "")

    def test_shared_hosting_subdomains_are_separate_sites(self):
        self.assertEqual(outreach.base_domain("foo.github.io"), "foo.github.io")
        self.assertEqual(outreach.pick_contact(["bar@github.io", "me@foo.github.io"], "foo.github.io"), "me@foo.github.io")

    def test_home_page_footer_of_another_company_is_not_an_address(self):
        pages = {"https://site.io/": "Site by <a href='mailto:hello@webagency.com'>Agency</a>"}
        found = outreach.find_contact(lambda u: (u, pages[u]) if u in pages else (_ for _ in ()).throw(OSError()),
                                      "", "site.io", ["/contact"])
        self.assertEqual(found["email"], "")

    def test_find_contact_walks_page_home_then_contact_pages(self):
        w = W(pages=ZIMA_PAGE)
        found = outreach.find_contact(w.fetch, "https://shop.zimaspace.com/blogs/top-10", "shop.zimaspace.com",
                                      ["/contact"])
        self.assertEqual(found["email"], "partner@zimaspace.com")
        self.assertEqual(found["where"], "https://zimaspace.com/contact")
        self.assertIn("Top 10 open-source", found["text"])


class Writing(unittest.TestCase):
    def test_tells_in_english(self):
        self.assertEqual(outreach.tells("Hi", "Plain ask. Thanks.", "en"), [])
        left = outreach.tells("Hi", "I hope this email finds you well — we leverage AI!!", "en")
        self.assertIn("em dash", left)
        self.assertIn("hype or AI word", left)
        self.assertIn("more than one exclamation mark", left)

    def test_three_voice_drafts_then_a_pick_and_a_draft_with_tells_is_passed_over(self):
        calls = []

        def claude(system, prompt, schema):
            calls.append(prompt[:30])
            if "ai_company" in schema["properties"]:
                return {"language": "en", "ai_company": False, "offer": "blog post", "detail": "their matrix",
                        "blurb": "Trina AX: a line", "post_idea": "A post", "subject": "Hello",
                        "body": "Hi Jonas,\nPlease add us."}
            if "pick" in schema["properties"]:
                self.assertIn("[3]", prompt)
                self.assertIn("not an AI", prompt)
                return {"pick": 1}
            n = len(calls)
            return ({"subject": "hello", "body": "I hope this email finds you well. Please add us."} if n == 2
                    else {"subject": "your matrix", "body": f"Please add us, draft {n}."})
        cfg = watch.CFG["outreach"]
        mail = outreach.write_email(claude, cfg, {"title": "t", "domain": "d.io", "page_url": "", "why": "", "line": "",
                                                  "text": ""})
        self.assertEqual(len(calls), 5)  # plan, three voice drafts, the pick
        self.assertEqual(mail["voice"], {"drafts": 3, "picked": 1, "used": 2})
        self.assertEqual(mail["tells"], [])
        self.assertTrue(mail["body"].startswith("Hi Jonas,\n\nPlease add us, draft 3."))
        self.assertIn("I won't follow up", mail["body"])
        self.assertTrue(mail["body"].endswith(cfg["signature"]))

    def test_voice_is_community_humanizers_persona(self):
        en = outreach.voice_system(watch.CFG["outreach"], "en")
        self.assertIn("you won't reread it", en)
        self.assertIn("you're not selling anything", en)
        self.assertIn("Never name Treesoop", en)
        ko = outreach.voice_system(watch.CFG["outreach"], "ko")
        self.assertIn("합쇼체", ko)
        if outreach.ko_skill():
            self.assertIn("### 3. Rewrite or write", ko)  # korean-humanizer's guide rides along for Korean

    def test_all_drafts_flagged_keeps_the_pick_with_its_flags(self):
        def claude(system, prompt, schema):
            if "ai_company" in schema["properties"]:
                return {"language": "en", "ai_company": False, "offer": "post", "subject": "s", "body": "Hi team,\nx"}
            if "pick" in schema["properties"]:
                return {"pick": 2}
            return {"subject": "s", "body": "We leverage this — please add us."}
        mail = outreach.write_email(claude, watch.CFG["outreach"], {"title": "t", "domain": "d.io", "page_url": "",
                                                                    "why": "", "line": "", "text": ""})
        self.assertEqual(mail["voice"]["used"], 2)
        self.assertIn("em dash", mail["tells"])

    @unittest.skipUnless(outreach.ko_skill() and outreach.shutil.which("node"), "needs node and korean-humanizer")
    def test_korean_email_is_checked_by_korean_humanizer(self):
        def claude(system, prompt, schema):
            if "ai_company" in schema["properties"]:
                return {"language": "ko", "ai_company": False, "offer": "post", "subject": "목록 건",
                        "body": "안녕하세요, Trina AX 팀입니다.\n목록에 넣어 주실 수 있을까요?"}
            if "pick" in schema["properties"]:
                return {"pick": 1}
            self.assertIn("메모:", prompt)
            return {"subject": "목록 건", "body": "글 잘 읽었습니다 — 목록에 넣어 주실 수 있을까요?"}
        mail = outreach.write_email(claude, watch.CFG["outreach"], {"title": "t", "domain": "d.kr", "page_url": "",
                                                                    "why": "", "line": "", "text": ""})
        self.assertTrue(mail["tells"])  # the em dash, found by korean-humanizer's checker
        self.assertTrue(mail["body"].startswith("안녕하세요, Trina AX 팀입니다."))
        self.assertIn("다시 연락드리지 않겠습니다", mail["body"])

    def test_korean_without_the_skill_is_flagged_not_silently_passed(self):
        with mock.patch.object(outreach, "KO_SKILL_DIRS", [Path("/nonexistent")]):
            self.assertIn("korean-humanizer checker not available", outreach.tells("제목", "본문", "ko"))

    def test_greeting_survives_the_voice_pass(self):
        def claude(system, prompt, schema):
            if "language" in schema["properties"]:
                return {"language": "en", "ai_company": False, "detail": "d", "fit": "f", "blurb": "b",
                        "post_idea": "p", "offer": "post", "subject": "your list", "body": "Hi Jonas,\n\nYour matrix."}
            return {"subject": "your list", "body": "Your matrix has a fit column."}
        mail = outreach.write_email(claude, watch.CFG["outreach"], {"title": "t", "domain": "d.io", "page_url": "",
                                                                    "why": "", "line": "", "text": ""})
        self.assertTrue(mail["body"].startswith("Hi Jonas,\n\nYour matrix has"))

    def test_subject_reads_like_a_note_not_a_pitch(self):
        ok = ["your open webui alternatives list", "question about your librechat comparison", "budgets page"]
        for subject in ok:
            self.assertEqual(outreach.tells(subject, "Hi Jonas, quick one.", "en"), [], subject)
        bad = {"Trina AX for your ranking": "subject names Trina AX",
               "Partnership opportunity": "subject reads like a pitch",
               "Feature your product on our blog": "subject reads like a pitch",
               "Quick question about your list": "subject reads like a pitch",
               "Your list: one more tool?": "subject has a colon, ! or ?",
               "a note about the comparison table you wrote last month on self hosting": "subject longer than 7 words"}
        for subject, why in bad.items():
            self.assertIn(why, outreach.tells(subject, "Hi Jonas, quick one.", "en"), subject)
        self.assertIn("names Trina AX", " ".join(outreach.tells("Trina AX 소개", "본문", "ko")))

    def test_naming_treesoop_is_flagged(self):
        self.assertIn("names Treesoop (we write as the Trina AX team)", outreach.tells("hi", "I'm at Treesoop.", "en"))
        self.assertIn("names Treesoop (we write as the Trina AX team)", outreach.tells("제목", "트리숲입니다.", "ko"))
        self.assertEqual(outreach.tells("your list", "Hi Jonas, quick one.", "en"), [])

    def test_an_email_without_any_greeting_gets_one(self):
        def claude(system, prompt, schema):
            if "language" in schema["properties"]:
                return {"language": "en", "ai_company": False, "detail": "d", "fit": "f", "blurb": "b",
                        "post_idea": "p", "offer": "post", "subject": "s", "body": "Your matrix."}
            return {"subject": "s", "body": "Your matrix has a fit column."}
        mail = outreach.write_email(claude, watch.CFG["outreach"], {"title": "t", "domain": "d.io", "page_url": "",
                                                                    "why": "", "line": "", "text": ""})
        self.assertTrue(mail["body"].startswith("Hi there,\n\nYour matrix"))

    def test_no_pdf_unless_switched_on(self):
        # a PDF from a stranger reads like marketing; it goes only when attach is true
        self.assertNotIn("PDF", outreach.footer(watch.CFG["outreach"], "en"))
        self.assertNotIn("PDF", outreach.footer(watch.CFG["outreach"], "ko"))

    def test_signed_by_a_person(self):
        cfg = {**watch.CFG["outreach"], "sender_name": "Raka"}
        self.assertTrue(outreach.footer(cfg, "en").split("\n\n")[-1].startswith("Raka\n"))
        self.assertIn("cold email from Raka", outreach.draft_system(cfg))

    def test_draft_prompt_asks_for_a_personal_email(self):
        s = outreach.draft_system(watch.CFG["outreach"])
        for want in ("detail", "blurb", "post_idea", "first person singular", "Trina AX blog"):
            self.assertIn(want, s)

    def test_korean_email_gets_the_korean_pdf(self):
        cfg = {**watch.CFG["outreach"], "attach": True}
        self.assertEqual(outreach.attachment(cfg, "ko").name, "trina-ax-onepager-ko.pdf")
        self.assertIn("PDF로 첨부했습니다", outreach.footer(cfg, "ko"))
        self.assertIsNone(outreach.attachment({**watch.CFG["outreach"], "attachments": {}}, "en"))
        self.assertNotIn("attached", outreach.footer({**watch.CFG["outreach"], "attachments": {}}, "en"))

    def test_korean_footer(self):
        self.assertIn("다시 연락드리지 않겠습니다", outreach.footer(watch.CFG["outreach"], "ko"))
        self.assertIn("Trina AX 팀", outreach.footer(watch.CFG["outreach"], "ko"))
        self.assertNotIn("트리숲", outreach.footer(watch.CFG["outreach"], "ko"))

    def test_draft_prompt_carries_the_brief_and_both_offers(self):
        s = outreach.draft_system(watch.CFG["outreach"])
        self.assertIn("never mention Treesoop", s)
        self.assertIn("https://ax.trina.app/blog", s)
        self.assertIn("Never claim Trina AX is widely cited", s)


class Run(Cfg):
    def test_dry_run_drafts_and_replies_in_the_cards_thread_without_mailing(self):
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE)
        notes = outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual(w.mails, [])
        self.assertEqual(state["outreach"]["zimaspace.com"]["status"], "drafted")
        self.assertEqual(len(w.cards), 1)
        card = w.cards[0]
        self.assertEqual(card["title"], "Email draft for zimaspace.com (A-017), not sent yet")
        self.assertEqual(card["thread"], watch.outreach_thread(ZIMA[0]))
        self.assertIn("Would go to: partner@zimaspace.com", card["text"])
        self.assertIn("Could you add Trina AX?", card["text"])
        self.assertEqual(w.gws.values["Outreach"][0], outreach.TAB_HEADER)
        self.assertEqual(w.gws.values["Outreach"][1][1:4], ["A-017", "zimaspace.com", "partner@zimaspace.com"])
        self.assertEqual(w.gws.values["Outreach"][1][6], "Draft (not sent)")
        self.assertIn("draft for partner@zimaspace.com", notes[0])
        # a drafted site is not drafted again while sending is off
        outreach.run(w, state, at(1, 17), sheet)
        self.assertEqual((w.drafts, len(w.cards)), (1, 1))

    def test_pdf_goes_only_with_a_draft_that_says_so(self):
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE)
        outreach.run(w, state, at(1, 14), sheet)  # drafted with attach off
        self.live(attach=True)
        outreach.run(w, state, at(2, 10), sheet)
        self.assertNotIn("attachments", w.mails[0][0])
        self.assertNotIn("Attachment:", w.cards[-1]["text"])

    def test_live_sends_once_from_contact_and_reuses_the_draft(self):
        Cfg.setUp(self, attach=True)
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE)
        outreach.run(w, state, at(1, 14), sheet)  # dry run first
        self.live(attach=True)
        outreach.run(w, state, at(2, 10), sheet)
        self.assertEqual(w.drafts, 1)  # the draft people saw is the one sent
        payload, key = w.mails[0]
        self.assertEqual(payload["from"], "Trina AX <contact@trina.app>")
        self.assertEqual(payload["reply_to"], "contact@trina.app")
        self.assertEqual(payload["to"], ["partner@zimaspace.com"])
        self.assertIn("Could you add Trina AX?", payload["text"])
        self.assertEqual(key, watch.idem(f"outreach:zimaspace.com:{state['outreach']['zimaspace.com']['at']}"))
        self.assertEqual(state["outreach"]["zimaspace.com"]["status"], "sent")
        self.assertEqual(w.cards[-1]["title"], "Email sent to zimaspace.com (A-017)")
        att = payload["attachments"][0]
        self.assertEqual(att["filename"], "Trina-AX-overview.pdf")
        self.assertTrue(outreach.base64.b64decode(att["content"]).startswith(b"%PDF"))
        self.assertIn("attached a one-page overview", payload["text"])
        self.assertIn("Attachment: trina-ax-onepager-en.pdf", w.cards[-1]["text"])
        self.assertEqual(w.cards[-1]["thread"], w.cards[0]["thread"])
        outreach.run(w, state, at(3, 10), sheet)
        self.assertEqual(len(w.mails), 1)  # one email per site, ever

    def test_a_refused_send_keeps_the_draft_retries_daily_the_same_email_then_gives_up(self):
        self.live()
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE, mail_fail="Resend refused it: HTTP 403 domain not verified")
        notes = outreach.run(w, state, at(1, 14), sheet)
        rec = state["outreach"]["zimaspace.com"]
        self.assertEqual((rec["status"], rec["fails"]), ("drafted", 1))
        self.assertEqual(w.cards, [])
        self.assertIn("not sent (Resend refused it: HTTP 403", notes[0])
        outreach.run(w, state, at(1, 18), sheet)  # same day: waits
        self.assertEqual(state["outreach"]["zimaspace.com"]["fails"], 1)
        outreach.run(w, state, at(2, 15), sheet)
        outreach.run(w, state, at(3, 16), sheet)
        self.assertEqual(state["outreach"]["zimaspace.com"]["status"], "failed")
        self.assertEqual(w.drafts, 1)  # every retry was the same stored email
        self.assertEqual(w.cards[-1]["title"], "Email to zimaspace.com (A-017) could not be sent")
        w.mail_fail = None
        outreach.run(w, state, at(5, 10), sheet)
        self.assertEqual(w.mails, [])  # given up for good

    def test_retry_after_a_refusal_sends_the_stored_email(self):
        self.live()
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE, mail_fail="Resend refused it: HTTP 500")
        outreach.run(w, state, at(1, 14), sheet)
        w.mail_fail = None
        outreach.run(w, state, at(2, 15), sheet)
        self.assertEqual((len(w.mails), w.drafts), (1, 1))
        self.assertEqual(state["outreach"]["zimaspace.com"]["status"], "sent")

    def test_no_answer_from_resend_is_never_retried(self):
        self.live()
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE)
        w.mail = lambda payload, key: (_ for _ in ()).throw(outreach.OutreachError("no answer", maybe_sent=True))
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual(state["outreach"]["zimaspace.com"]["status"], "unknown")
        self.assertIn("may have gone out", w.cards[0]["title"])
        self.assertEqual(w.gws.values["Outreach"][1][6], "Maybe sent (check)")
        w.mail = lambda payload, key: self.fail("retried an email that may have gone out")
        outreach.run(w, state, at(3, 14), sheet)

    def test_missing_key_records_nothing(self):
        self.live()
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE)
        w.mail = lambda payload, key: (_ for _ in ()).throw(outreach.OutreachError("RESEND_API_KEY is not set", setup=True))
        notes = outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual((state["outreach"], w.cards), ({}, []))
        self.assertIn("not sending (RESEND_API_KEY is not set)", notes[0])

    def test_two_cards_on_one_site_in_one_look_make_one_email(self):
        self.live()
        a = action("A-003", "listed:blog.zimaspace.com/x")
        b = action("A-004", "listed:shop.zimaspace.com/y")
        state, sheet = setup(a, b)
        w = W(pages={"https://blog.zimaspace.com/x": "hello@zimaspace.com", "https://shop.zimaspace.com/y": ""})
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual(len(w.mails), 1)
        self.assertEqual(len(w.cards), 1)

    def test_no_address_then_second_card_on_that_site_does_nothing(self):
        a = action("A-003", "listed:blog.nomail.io/x")
        b = action("A-004", "listed:www.nomail.io/y")
        state, sheet = setup(a, b)
        w = W(pages={})
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual([c["title"] for c in w.cards], ["No email found for nomail.io (A-003)"])
        outreach.run(w, state, at(2, 14), sheet)
        self.assertEqual(len(w.cards), 1)

    def test_only_new_rows_on_new_sites(self):
        other = action("A-003", "listed:blog.zimaspace.com/other")
        state, sheet = setup(ZIMA, other)
        sheet["A-017"]["Status"] = "Doing"  # someone is on it by hand
        w = W(pages={**ZIMA_PAGE, "https://blog.zimaspace.com/other": "mail partner@zimaspace.com"})
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual([c["title"] for c in w.cards], ["Email draft for zimaspace.com (A-003), not sent yet"])
        sheet["A-017"]["Status"] = "New"
        outreach.run(w, state, at(1, 17), sheet)
        self.assertEqual(len(w.cards), 1)  # same site (zimaspace.com): never a second email

    def test_no_address_posts_a_note_once(self):
        acts = action("A-013", "listed:brside.com:ai guardrails", link="https://www.google.com/search?q=x")
        state, sheet = setup(acts)
        w = W(pages={"https://brside.com/contact": "<form>contact us</form>"})
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual(state["outreach"]["brside.com"]["status"], "no-contact")
        self.assertEqual(w.cards[0]["title"], "No email found for brside.com (A-013)")
        self.assertIn("Contact page: https://brside.com/contact", w.cards[0]["text"])
        self.assertEqual(w.drafts, 0)
        outreach.run(w, state, at(2, 14), sheet)
        self.assertEqual(len(w.cards), 1)

    def test_daily_cap_and_sites_per_look(self):
        acts = [action(f"A-{i:03}", f"listed:site{i}.io/list") for i in range(1, 6)]
        pages = {f"https://site{i}.io/list": f"hello@site{i}.io" for i in range(1, 6)}
        state, sheet = setup(*acts)
        w = W(pages=pages)
        outreach.run(w, state, at(1, 10), sheet)
        self.assertEqual(w.drafts, 2)  # sites_per_look
        outreach.run(w, state, at(1, 12), sheet)
        self.assertEqual(w.drafts, 3)  # emails_per_day
        outreach.run(w, state, at(2, 10), sheet)
        self.assertEqual(w.drafts, 5)

    def test_quiet_at_night_without_a_sheet_and_when_disabled(self):
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE)
        self.assertEqual(outreach.run(w, state, at(1, 22), sheet), [])
        self.assertEqual(outreach.run(w, state, at(1, 14), None), [])
        with mock.patch.dict(watch.CFG, {"outreach": {**watch.CFG["outreach"], "enabled": False}}):
            self.assertEqual(outreach.run(w, state, at(1, 14), sheet), [])
        self.assertEqual(w.cards, [])

    def test_look_dry_run_writes_nothing(self):
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE, dry=True)
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual((w.cards, w.mails, state["outreach"], w.gws.values), ([], [], {}, {}))
        self.assertIn("would reply in the card's thread", w.out.getvalue())

    def test_room_down_still_records_the_email(self):
        self.live()
        state, sheet = setup(ZIMA)
        w = W(pages=ZIMA_PAGE, send_fail=True)
        outreach.run(w, state, at(1, 14), sheet)
        self.assertEqual(state["outreach"]["zimaspace.com"]["status"], "sent")
        self.assertIn("outreach notice not posted", w.report["events"][0])


class Key(unittest.TestCase):
    def test_key_read_from_env_file_and_never_in_errors(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / "env"
            env.write_text(f"TRINA_ROOM_WEBHOOK_URL=https://x\nexport RESEND_API_KEY='{KEY}'\n")
            with mock.patch.object(outreach, "ENV_FILE", env):
                self.assertEqual(outreach.api_key(), KEY)

                class Resp(io.BytesIO):
                    def close(self):
                        pass
                err = urllib.error.HTTPError(outreach.RESEND_URL, 422, "x", {},
                                             Resp(json.dumps({"message": f"bad key {KEY}"}).encode()))
                with mock.patch("urllib.request.urlopen", side_effect=err):
                    with self.assertRaises(outreach.OutreachError) as ctx:
                        outreach.resend_mail({"to": ["a@b.io"]}, "k")
                self.assertNotIn(KEY, str(ctx.exception))
                self.assertIn("HTTP 422", str(ctx.exception))
            env.write_text("TRINA_ROOM_WEBHOOK_URL=https://x\n")
            with mock.patch.object(outreach, "ENV_FILE", env):
                with self.assertRaises(outreach.OutreachError) as ctx:
                    outreach.api_key()
                self.assertIn("RESEND_API_KEY is not set", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
