import base64
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from types import SimpleNamespace
import socket
import unittest
from unittest.mock import AsyncMock, Mock

from app.agents.gmail import GmailAgent
from app.rules.validation import validate_options
from app.services.control import SiftCancelled
from app.services import unsubscribe as service

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)


def message(sender, days=0, header="<https://list.example/u?id=1>",
            post="List-Unsubscribe=One-Click", subject="News", message_id=None):
    return SimpleNamespace(
        id=message_id or f"{sender}-{days}", sender=sender, name=sender.split("@")[0].title(),
        subject=subject, received=NOW - timedelta(days=days),
        list_unsubscribe=header, list_unsubscribe_post=post)


def public(host, port, type=None):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class ParsingTests(unittest.TestCase):
    def test_one_click_requires_https_and_post_header(self):
        header = "<mailto:leave@list.example?subject=stop>, <https://list.example/u?x=1>"
        self.assertEqual(service.parse_list_unsubscribe(header, "List-Unsubscribe=One-Click"),
                         ("https://list.example/u?x=1", "mailto:leave@list.example?subject=stop",
                          "https://list.example/u?x=1"))
        self.assertIsNone(service.parse_list_unsubscribe(header, "")[0])
        self.assertIsNone(service.parse_list_unsubscribe(
            "<http://list.example/u>", "List-Unsubscribe=One-Click")[0])

    def test_folded_header_whitespace_is_removed(self):
        _, _, web = service.parse_list_unsubscribe("<https://list.example/\r\n  u?id=7>")
        self.assertEqual(web, "https://list.example/u?id=7")

    def test_garbage_header_has_no_method(self):
        self.assertEqual(service.parse_list_unsubscribe("unsubscribe please"), (None, None, None))
        self.assertEqual(service.parse_list_unsubscribe("<javascript:alert(1)>"), (None, None, None))

    def test_mailto_parsing_and_rejection(self):
        self.assertEqual(service.parse_mailto("mailto:a@list.example?subject=Remove%20me"),
                         ("a@list.example", "Remove me", "unsubscribe"))
        self.assertEqual(service.parse_mailto("mailto:?to=b@list.example")[0], "b@list.example")
        for bad in ("mailto:a@x.com,b@y.com", "mailto:nobody", "mailto:a@x.com?subject=a%0Abcc:x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                service.parse_mailto(bad)


class GroupingTests(unittest.TestCase):
    def test_groups_by_sender_with_newest_method_and_count(self):
        messages = [
            message("news@shop.example", days=5, header="<mailto:old@shop.example>", post=""),
            message("news@shop.example", days=1, subject="Newest"),
            message("NEWS@shop.example", days=3),
            message("friend@home.example", header=""),
            message("other@blog.example", days=2, header="<https://blog.example/u>", post=""),
        ]
        result = service.group_subscriptions(messages)
        self.assertEqual([item.sender for item in result], ["news@shop.example", "other@blog.example"])
        shop = result[0]
        self.assertEqual((shop.count, shop.latest_subject, shop.method), (3, "Newest", "One-click"))
        self.assertEqual(result[1].method, "Web page")

    def test_kept_and_recently_unsubscribed_senders_are_hidden(self):
        messages = [message("a@x.example"), message("b@x.example"),
                    message("c@x.example", days=0)]
        history = {"b@x.example": (NOW - timedelta(days=2)).isoformat(),
                   "c@x.example": (NOW - timedelta(days=30)).isoformat().replace("+00:00", "Z")}
        result = service.group_subscriptions(messages, keep=["A@X.example"], unsubscribed=history)
        self.assertEqual([item.sender for item in result], ["c@x.example"])
        self.assertIn("Still emailing", result[0].note)


class SafetyTests(unittest.TestCase):
    def test_private_and_non_https_targets_are_refused(self):
        def private(host, port, type=None):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.1", port))]
        post = Mock()
        for url, resolver in (("https://router.local/u", private), ("http://list.example/u", public),
                              ("https://user:pw@list.example/u", public)):
            with self.subTest(url=url), self.assertRaises(ValueError):
                service.one_click_post(url, post, resolver)
        post.assert_not_called()

    def test_http_error_status_is_failure(self):
        with self.assertRaisesRegex(ValueError, "HTTP 500"):
            service.one_click_post("https://list.example/u",
                                   Mock(return_value=SimpleNamespace(status_code=500)), public)


class UnsubscribeTests(unittest.IsolatedAsyncioTestCase):
    def items(self):
        return service.group_subscriptions([
            message("one@a.example"),
            message("mail@b.example", header="<mailto:leave@b.example?subject=bye>", post=""),
            message("web@c.example", header="<https://c.example/u>", post=""),
            message("fallback@d.example",
                    header="<https://d.example/u>, <mailto:leave@d.example>"),
        ])

    async def test_methods_fallbacks_and_statuses(self):
        agent = Mock(send_unsubscribe_email=AsyncMock())

        def post(url):
            return SimpleNamespace(status_code=503 if "d.example" in url else 200)
        items = await service.unsubscribe(agent, self.items(), http_post=post, resolve=public)
        status = {item.sender: item.status for item in items}
        self.assertEqual(status, {"one@a.example": "done", "mail@b.example": "done",
                                  "web@c.example": "manual", "fallback@d.example": "done"})
        sent = [call.args for call in agent.send_unsubscribe_email.await_args_list]
        self.assertCountEqual(sent, [("leave@b.example", "bye", "unsubscribe"),
                                ("leave@d.example", "unsubscribe", "unsubscribe")])

    async def test_never_fetches_plain_web_links(self):
        post = Mock()
        items = service.group_subscriptions([message("web@c.example", header="<https://c.example/u>", post="")])
        await service.unsubscribe(Mock(), items, http_post=post, resolve=public)
        post.assert_not_called()
        self.assertEqual(items[0].status, "manual")

    async def test_cancel_stops_before_next_sender(self):
        cancel = Mock(is_set=Mock(return_value=True))
        with self.assertRaises(SiftCancelled):
            await service.unsubscribe(Mock(), self.items(), cancel, http_post=Mock(), resolve=public)


class GmailUnsubscribeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Mock()
        self.agent = GmailAgent(self.client)
        self.messages = self.client.users.return_value.messages.return_value

    def record(self, message_id, unsubscribe="<https://x.example/u>"):
        headers = [{"name": "From", "value": f"Shop <{message_id}@shop.example>"},
                   {"name": "Subject", "value": "Sale"}]
        if unsubscribe:
            headers.append({"name": "List-Unsubscribe", "value": unsubscribe})
        return {"id": message_id, "internalDate": "1700000000000", "payload": {"headers": headers}}

    async def test_scans_metadata_in_batches_and_retries_failures(self):
        self.messages.list.return_value.execute.side_effect = [
            {"messages": [{"id": f"m{i}"} for i in range(30)], "nextPageToken": "p2"},
            {"messages": [{"id": "m30"}]},
        ]
        self.messages.get.side_effect = lambda **kwargs: Mock(
            id=kwargs["id"], execute=Mock(return_value=self.record(kwargs["id"])))
        batches = []

        def new_batch(callback):
            batch = Mock(requests=[])
            batch.add.side_effect = lambda request, request_id: batch.requests.append(request_id)

            def run():
                for request_id in batch.requests:
                    if request_id == "m3":
                        callback(request_id, None, Exception("429"))
                    else:
                        callback(request_id, self.record(request_id), None)
            batch.execute.side_effect = run
            batches.append(batch)
            return batch
        self.client.new_batch_http_request.side_effect = new_batch
        progress = Mock()
        records = await self.agent.get_list_headers(31, progress=progress)
        self.assertEqual([record.id for record in records], [f"m{i}" for i in range(31)])
        self.assertEqual([len(batch.requests) for batch in batches], [25, 6])
        self.assertEqual(records[3].sender, "m3@shop.example")
        self.assertEqual(records[0].list_unsubscribe, "<https://x.example/u>")
        self.assertEqual(self.messages.get.call_args.kwargs["format"], "metadata")
        progress.assert_called_with("Scanning for mailing lists...", 31, 31)

    async def test_send_unsubscribe_email(self):
        await self.agent.send_unsubscribe_email("leave@list.example", "unsubscribe", "please")
        raw = self.messages.send.call_args.kwargs["body"]["raw"]
        sent = message_from_bytes(base64.urlsafe_b64decode(raw))
        self.assertEqual((sent["To"], sent["Subject"]), ("leave@list.example", "unsubscribe"))

    async def test_microsoft_reports_unsupported(self):
        from app.agents.microsoft import MicrosoftGraphAgent
        agent = MicrosoftGraphAgent(Mock())
        self.assertFalse(agent.supports_unsubscribe)
        with self.assertRaises(NotImplementedError):
            await agent.get_list_headers()


class SettingsTests(unittest.TestCase):
    def test_unsubscribe_settings_validation(self):
        validate_options({"unsubscribe_keep": ["a@b.example"], "unsubscribed": {"a@b.example": "2026-01-01T00:00:00Z"}})
        for bad in ({"unsubscribe_keep": "a"}, {"unsubscribe_keep": [1]},
                    {"unsubscribed": []}, {"unsubscribed": {"a": 1}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_options(bad)


if __name__ == "__main__":
    unittest.main()
