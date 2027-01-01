import email
import email.policy
import io
import json
import sqlite3
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import mail
import main
import sorter
from store import SCHEMA, Store


def make(gmail_id="1", message_id="<a>", account="me@gmail.com", text="hello", links=()):
    return mail.Mail(account, gmail_id, "7" + gmail_id, message_id, "Ann <ann@x.com>", "Hi", datetime.now(UTC).isoformat(),
                     text, list(links))


def item(category="opportunity", link=None, title="Data Engineer"):
    return {"category": category, "title": title, "company": "Acme", "location": "Los Angeles",
            "relocation": True, "deadline": None, "reason": "Fits.", "link": link}


class MailTests(unittest.TestCase):
    def test_html_links_become_markers(self):
        msg = email.message_from_string(
            "Content-Type: text/html\n\n<style>x{}</style><p>Data  Engineer</p>"
            "<a href='https://x.com/1'>Apply</a><a href='javascript:bad()'>No</a>", policy=email.policy.default)
        text, links = mail.extract_text(msg)
        self.assertEqual(links, ["https://x.com/1"])
        self.assertEqual(text, "Data Engineer\nApply [L0] No")

    def test_plain_text_and_broken_charset(self):
        msg = email.message_from_bytes(
            b"Content-Type: text/plain; charset=nope\n\nGo https://x.com/a now", policy=email.policy.default)
        self.assertEqual(mail.extract_text(msg), ("Go [L0] now", ["https://x.com/a"]))

    def test_readers_own_linkedin_headline_is_removed(self):
        msg = email.message_from_string(
            "Content-Type: text/plain\n\nNurse job\nThis email was intended for Ann (SQL | Python)\nHelp",
            policy=email.policy.default)
        self.assertNotIn("SQL", mail.extract_text(msg)[0])

    @patch("mail.imaplib.IMAP4_SSL")
    def test_fetch_is_read_only_newest_first_and_skips_seen(self, ssl_class):
        imap = ssl_class.return_value.__enter__.return_value
        imap.select.return_value = ("OK", [b"3"])

        def uid(command, *args):
            if command == "SEARCH":
                return "OK", [b"7 8 9"]
            if args[1] == "(X-GM-MSGID)":
                return "OK", [b"1 (X-GM-MSGID 70 UID 7)", b"2 (X-GM-MSGID 80 UID 8)", b"3 (X-GM-MSGID 90 UID 9)"]
            return "OK", [part for n in sorted(args[0].split(",")) for part in (  # Gmail answers in its own order
                (b'1 (X-GM-MSGID %d X-GM-THRID 5 UID %d INTERNALDATE "27-Dec-2026 02:00:00 -0800" BODY[]<0> {9}'
                 % (int(n) * 10, int(n)), b"Subject: S\n\nbody"), b")")]
        imap.uid.side_effect = uid
        mails = mail.fetch_unseen("me@gmail.com", "pw", lambda gmail_id: gmail_id == "80")
        self.assertEqual([m.gmail_id for m in mails], ["90", "70"])
        self.assertEqual(mails[0].received, "2026-12-27T10:00:00+00:00")
        newest = mail.fetch_unseen("me@gmail.com", "pw", lambda gmail_id: False, limit=1)
        self.assertEqual([m.gmail_id for m in newest], ["90"])
        imap.select.assert_called_with("INBOX", readonly=True)


class SorterTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def sort(self, mails, **ask):
        with patch("sorter.ask", **ask), patch("builtins.print"):
            sorter.sort_all("key", "profile", mails, self.store, sleep=lambda s: None)

    def test_saves_items_and_only_uses_links_from_the_email(self):
        self.sort([make(links=["https://x.com/1"])], return_value={
            0: [item(link=0), item(link=9, title="B"), item(title="C"), item(title="D")]})
        self.assertEqual([i["link"] for i in self.store.items_after(0)], ["https://x.com/1", None, None])
        self.assertTrue(self.store.is_done("me@gmail.com", "1"))

    def test_an_email_the_ai_skips_is_retried_then_shown_as_maybe(self):
        for attempt in range(sorter.MAX_ATTEMPTS):
            self.assertFalse(self.store.is_done("me@gmail.com", "1"))
            self.sort([make()], return_value={})
        self.assertEqual([i["category"] for i in self.store.items_after(0)], ["maybe"])

    def test_repeated_posting_is_listed_once(self):
        self.sort([make("1", "<1>"), make("2", "<2>")], return_value={0: [item()], 1: [item(), item(title="Other")]})
        self.assertEqual([i["title"] for i in self.store.items_after(0)], ["Data Engineer", "Other"])

    def test_running_out_of_quota_keeps_the_rest_queued(self):
        long = "x" * sorter.EMAIL_CHARS
        mails = [make(str(n), f"<{n}>", text=long) for n in range(4)]
        with self.assertRaises(sorter.OutOfQuota):
            self.sort(mails, side_effect=[{0: [], 1: []}, sorter.OutOfQuota(9999)])
        self.assertEqual([self.store.is_done("me@gmail.com", str(n)) for n in range(4)], [True, True, False, False])
        self.assertEqual(self.store.attempts(mails[2]), 0)

    def test_short_rate_limit_is_waited_out(self):
        self.sort([make()], side_effect=[sorter.OutOfQuota(5), {0: []}])
        self.assertTrue(self.store.is_done("me@gmail.com", "1"))

    def test_ask_reads_answer_and_maps_errors(self):
        content = json.dumps({"email_0": []})
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(
            json.dumps({"choices": [{"message": {"content": content}}]}).encode())
        with patch("groq.urllib.request.urlopen", return_value=response):
            self.assertEqual(sorter.ask("k", "p", [make()]), {0: []})
        for code, expected in ((429, sorter.OutOfQuota), (400, sorter.BadAnswer), (401, RuntimeError)):
            error = urllib.error.HTTPError("u", code, "m", {}, io.BytesIO(b"why"))
            with patch("groq.urllib.request.urlopen", side_effect=error), self.assertRaises(expected):
                sorter.ask("k", "p", [make()])


class MainTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)

    def test_same_email_in_two_accounts_shows_once_and_bad_account_is_reported(self):
        inboxes = {"a@gmail.com": [make("1", "<same>", "a@gmail.com")],
                   "b@gmail.com": [make("2", "<same>", "b@gmail.com")]}

        def fetch(address, password, is_seen, days, limit):
            if address not in inboxes:
                raise OSError("login failed")
            return [m for m in inboxes[address] if not is_seen(m.gmail_id)]
        logins = [("a@gmail.com", "x"), ("b@gmail.com", "x"), ("c@gmail.com", "x")]
        with patch("mail.fetch_unseen", fetch), patch("sorter.ask", return_value={0: [item()]}) as ask, \
                patch("builtins.print"):
            problems = main.check(self.store, logins, "k", "p")
            main.check(self.store, logins, "k", "p")
        self.assertEqual(problems, ["Could not read c@gmail.com: login failed"])
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(len(self.store.items_after(0)), 1)
        self.assertTrue(self.store.is_done("b@gmail.com", "2"))

    def test_summary(self):
        self.store.finish(make("255"), [item()])
        text = main.summary(self.store.items_after(0))
        self.assertIn("OPPORTUNITIES\n#1 Data Engineer | Acme | Los Angeles (relocation)", text)
        self.assertIn("#me%40gmail.com/255/7255", text)
        self.assertEqual(main.summary([]), "Nothing to report.")

    def test_items_saved_before_thread_ids_still_open(self):
        with tempfile.NamedTemporaryFile() as file:
            old = sqlite3.connect(file.name)
            old.executescript(SCHEMA)
            old.execute("INSERT INTO items (account, gmail_id) VALUES ('me@gmail.com', '255')")
            old.commit()
            old.close()
            for _ in range(2):  # the second start must not add the column again
                store = Store(file.name)
                row = store.item(1)
                store.db.close()
        link = main.gmail_link(row["account"], row["gmail_id"], row["thread_id"])
        self.assertTrue(link.endswith("#me%40gmail.com/255/255"))

    def test_accounts(self):
        self.assertEqual(main.accounts("a@x.com:ab cd, b@x.com:ef"), [("a@x.com", "abcd"), ("b@x.com", "ef")])
        with self.assertRaises(SystemExit):
            main.accounts("a@x.com")


if __name__ == "__main__":
    unittest.main()
