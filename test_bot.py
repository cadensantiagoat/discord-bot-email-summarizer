import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

import numpy as np

import bot
import groq
import rag
from store import Store
from test_inbox_scout import item, make


def at(hour, minute=0, day=30):
    return datetime(2026, 12, day, hour, minute, tzinfo=bot.ZONE)


def vector(*numbers):
    return np.array(numbers, np.float32).tobytes()


class FakeModel:
    def embed(self, texts, batch_size=None):
        return (np.array([1, 0], np.float32) for _ in texts)


class IndexTests(unittest.TestCase):
    def test_each_email_is_indexed_once_and_old_ones_are_dropped(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        long, old = make("1", text="a" * 50_000), make("2")
        old.received = "2020-01-01T00:00:00+00:00"
        mails = [long, old]

        def fetch(address, password, is_seen, days, size, folder):
            return [m for m in mails if not is_seen(m.gmail_id)][:size]
        with patch("rag._model", return_value=FakeModel()), patch("mail.fetch_unseen", side_effect=fetch):
            rag.index(store, [("me@gmail.com", "pw")], size=1)
        self.assertEqual(len(store.vectors(90)), rag.MAX_CHUNKS)
        self.assertTrue(store.is_indexed("me@gmail.com", "2"))
        store.prune()
        self.assertFalse(store.is_indexed("me@gmail.com", "2"))


class TickTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.check, self.send = AsyncMock(return_value=[]), AsyncMock()

    async def tick(self, now):
        self.send.reset_mock()
        await bot.tick(now, self.store, self.check, self.send)
        return "\n".join(block for call in self.send.call_args_list for block in call.args[0])

    async def test_summary_once_a_day_even_when_empty(self):
        self.assertIn("Nothing to report", await self.tick(at(8)))
        self.assertEqual(await self.tick(at(8, 15)), "")
        self.assertIn("Nothing to report", await self.tick(at(9, day=31)))  # late start still sends it

    async def test_urgent_waits_out_quiet_hours_and_is_not_sent_twice(self):
        self.store.finish(make(), [item("urgent")])
        self.assertEqual(await self.tick(at(23)), "")
        self.assertEqual(await self.tick(at(7, 45)), "")
        self.assertIn("Urgent", await self.tick(at(8)))
        self.assertEqual(await self.tick(at(8, 15)), "")

    async def test_daytime_alerts_only_for_urgent(self):
        await self.tick(at(8))
        self.store.finish(make("1", "<1>"), [item("important", title="Bill")])
        self.assertEqual(await self.tick(at(12)), "")
        self.store.finish(make("2", "<2>"), [item("urgent", title="Reply now")])
        self.assertIn("Reply now", await self.tick(at(12, 15)))
        self.assertEqual(await self.tick(at(12, 30)), "")
        morning = await self.tick(at(8, day=31))
        self.assertIn("Bill", morning)

    async def test_failed_send_is_repeated(self):
        self.store.finish(make(), [item()])
        self.send.side_effect = OSError
        with self.assertRaises(OSError):
            await self.tick(at(8))
        self.send.side_effect = None
        self.assertIn("Data Engineer", await self.tick(at(8, 15)))

    async def test_backlog_runs_once_a_night_and_problems_reach_the_summary(self):
        self.check.return_value = ["Could not read me"]
        await self.tick(at(3))
        await self.tick(at(3, 15))
        self.check.assert_awaited_once_with(**bot.NIGHT_CHECK)
        self.assertIn("Could not read me", await self.tick(at(8)))


class AssistantTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.store.finish(make("255"), [item()])
        self.assistant = bot.Assistant(self.store, [("me@gmail.com", "pw")], "key")

    async def reply(self, *answers, **route):
        first = {"action": "help", "number": None, "words": None, "days": None} | route
        with patch("groq.complete", side_effect=[first, *answers]) as self.complete:
            return "\n".join(await self.assistant.reply("question"))

    async def test_details_reads_the_email_and_drops_links(self):
        with patch("mail.fetch_many", return_value=[make(text="Pays $50")]) as fetch:
            text = await self.reply("Pays $50, see https://evil.example/x", action="details", number=1)
        fetch.assert_called_once_with("me@gmail.com", "pw", ["255"])
        self.assertIn("Pays $50, see (link)", text)
        self.assertEqual(self.assistant.last, 1)

    async def test_deleted_email_and_unknown_number(self):
        with patch("mail.fetch_many", return_value=[]):
            self.assertIn("gone", await self.reply(action="details", number=1))
        self.assertIn("Which one?", await self.reply(action="details", number=99))

    async def test_email_link(self):
        self.assertIn("/255/7255", await self.reply(action="email", number=1))

    async def test_search_uses_records_then_gmail(self):
        with patch("mail.search", return_value=[make("16", text="")]) as search:
            self.assertIn("#1 Data Engineer", await self.reply(action="search", words="engineering acme"))
            search.assert_not_called()
            self.assertIn("/16/716", await self.reply(action="search", words="nurse"))
            for gmail_id in ("16", "17"):
                self.store.add_vectors(make(gmail_id), [vector(1, 0)])
            with (patch("rag._model", return_value=FakeModel()),
                  patch("mail.fetch_many", return_value=[make("16"), make("17")])):
                text = await self.reply(action="search", words="nurse")
            self.assertIn("/17/717", text.split("close in meaning")[1])
            self.assertEqual(text.count("/16/716"), 1)

    async def test_question_is_answered_from_the_closest_emails_with_sources(self):
        near, far = make("16", text="needs SQL"), make("17", text="lunch")
        self.store.add_vectors(near, [vector(0, 1), vector(1, 0)])
        self.store.add_vectors(far, [vector(0.5, 0.5)])
        near.text = "x" * rag.CHUNK_CHARS + "needs SQL"
        answer = "Acme 【1†L2】 and [1] but not [9] https://evil.example/x"
        with patch("rag._model", return_value=FakeModel()), patch("mail.fetch_many", return_value=[far, near]):
            text = await self.reply(answer, action="ask")
        prompt = self.complete.call_args.args[3]
        self.assertLess(prompt.index("needs SQL"), prompt.index("lunch"))  # closest first, and its closest part
        self.assertIn("Acme [1] and [1] but not [9] (link)", text)
        self.assertEqual(text.count("Open email"), 1)  # only real, distinct sources
        self.assertIn("/16/716", text)

    async def test_question_uses_the_other_model_when_the_first_runs_out(self):
        self.store.add_vectors(make("16"), [vector(1, 0)])
        with patch("rag._model", return_value=FakeModel()), patch("mail.fetch_many", return_value=[make("16")]):
            self.assertIn("Yes [1]", await self.reply(groq.OutOfQuota(9), "Yes [1]", action="ask"))
            self.assertIn("free allowance", await self.reply(groq.OutOfQuota(9), groq.OutOfQuota(9), action="ask"))

    def test_one_long_email_cannot_crowd_out_the_rest(self):
        self.store.add_vectors(make("16"), [vector(1, 0)] * 8)
        self.store.add_vectors(make("17"), [vector(0, 1)])
        with patch("rag._model", return_value=FakeModel()):
            found = rag.nearest(self.store.vectors(90), "q", limit=4)
        self.assertEqual([(i, len(n)) for _, i, n in found], [("16", 3), ("17", 1)])

    async def test_search_that_finds_nothing_falls_back_to_meaning(self):
        self.store.add_vectors(make("16"), [vector(1, 0)])
        answer = "It was a nurse job [1]"
        with (patch("rag._model", return_value=FakeModel()), patch("mail.search", return_value=[]),
              patch("mail.fetch_many", return_value=[make("16")])):
            self.assertIn("nurse job", await self.reply(answer, action="search", words="nurse"))

    async def test_question_with_nothing_indexed(self):
        self.assertIn("found no emails", await self.reply(action="ask"))

    async def test_out_of_quota(self):
        with patch("groq.complete", side_effect=groq.OutOfQuota(90)):
            self.assertIn("0:01:30", (await self.assistant.reply("hi"))[0])


class FormatTests(unittest.TestCase):
    def test_untrusted_text_cannot_add_links_or_formatting(self):
        self.assertEqual(bot.plain("**hi**\n[x](https://evil.example)"), r"\*\*hi\*\* \[x]((link)")
        self.assertEqual(bot.link("Go", "https://x.com/a>) b"), "[Go](<https://x.com/a%3E%29%20b>)")

    def test_long_posting_links_only_show_for_a_single_item(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        store.finish(make(links=["https://x.com/" + "a" * 300]), [item(link="https://x.com/" + "a" * 300)])
        self.assertNotIn("Posting on", bot.show(store.item(1)))
        self.assertIn("Posting on x.com", bot.show(store.item(1), longest_link=1000))

    def test_messages_fit_discord(self):
        out = bot.messages(["a" * 1000, "b" * 800, "c" * 4000])
        self.assertEqual([len(m) for m in out], [1802, 1900, 1900, 200])


if __name__ == "__main__":
    unittest.main()
