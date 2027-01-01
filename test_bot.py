import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

import bot
import groq
from store import Store
from test_inbox_scout import item, make


def at(hour, minute=0, day=30):
    return datetime(2026, 12, day, hour, minute, tzinfo=bot.ZONE)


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
        with patch("mail.fetch_one", return_value=make(text="Pays $50")) as fetch:
            text = await self.reply("Pays $50, see https://evil.example/x", action="details", number=1)
        fetch.assert_called_once_with("me@gmail.com", "pw", "255")
        self.assertIn("Pays $50, see (link)", text)
        self.assertEqual(self.assistant.last, 1)

    async def test_deleted_email_and_unknown_number(self):
        with patch("mail.fetch_one", return_value=None):
            self.assertIn("gone", await self.reply(action="details", number=1))
        self.assertIn("Which one?", await self.reply(action="details", number=99))

    async def test_email_link(self):
        self.assertIn("/255/7255", await self.reply(action="email", number=1))

    async def test_search_uses_records_then_gmail(self):
        with patch("mail.search", return_value=[make("16", text="")]) as search:
            self.assertIn("#1 Data Engineer", await self.reply(action="search", words="engineering acme"))
            search.assert_not_called()
            self.assertIn("/16/716", await self.reply(action="search", words="nurse"))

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
