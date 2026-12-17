import json
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from googleapiclient.errors import HttpError

from app.agents import gmail_quota
from app.agents.gmail import GmailAgent
from app.services.control import SiftCancelled
from tests.fakes import make_email
from tests.test_agents import record


def http_error(status=403, reason="rateLimitExceeded"):
    content = json.dumps({"error": {"message": reason, "errors": [{"reason": reason}]}})
    return HttpError(SimpleNamespace(status=status, reason=reason), content.encode())


class GmailQuotaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.waits = []
        self.client = Mock()
        self.messages = self.client.users.return_value.messages.return_value
        self.agent = GmailAgent(self.client)
        for target, replacement in (("monotonic", lambda: self.now), ("sleep", self.sleep)):
            patcher = patch.object(gmail_quota.time, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds

    async def test_large_sift_never_exceeds_the_per_minute_limit(self):
        spent = []

        def get(**kwargs):
            def execute():
                spent.append((self.now, 60))
                self.now += 0.2
                return record(kwargs["id"], int(kwargs["id"]) * 1000)
            return Mock(execute=execute)
        self.messages.get.side_effect = get
        self.messages.list.return_value.execute.return_value = {
            "messages": [{"id": str(i)} for i in range(300, 0, -1)]}
        progress = Mock()
        emails = await self.agent.get_emails(max_emails=200, oldest_first=True, progress=progress)
        self.assertEqual([email.id for email in emails], [str(i) for i in range(1, 201)])
        self.assertTrue(self.waits)
        for start, _ in spent:
            self.assertLessEqual(sum(cost for at, cost in spent if start <= at < start + 60), 6000)
        progress.assert_any_call("Waiting for Gmail's per-minute limit...", 89, 200)
        progress.assert_called_with("Reading emails...", 200, 200)

    async def test_rate_limited_action_is_retried_with_backoff(self):
        for error in (http_error(), http_error(reason="userRateLimitExceeded"), http_error(429)):
            with self.subTest(error=error):
                self.waits.clear()
                self.messages.trash.return_value.execute.side_effect = [error, error, {"id": "a"}]
                await self.agent.delete(make_email())
                self.assertEqual([int(wait) for wait in self.waits], [1, 2])

    async def test_other_errors_are_not_retried(self):
        for error in (http_error(reason="insufficientPermissions"),
                      http_error(reason="dailyLimitExceeded"), http_error(500, "backendError")):
            with self.subTest(error=error):
                execute = self.messages.trash.return_value.execute
                execute.reset_mock()
                execute.side_effect = error
                with self.assertRaises(HttpError):
                    await self.agent.delete(make_email())
                execute.assert_called_once()
        self.assertEqual(self.waits, [])

    async def test_persistent_limit_gives_up_with_a_clear_message(self):
        self.messages.trash.return_value.execute.side_effect = http_error()
        with self.assertRaisesRegex(gmail_quota.GmailRateLimited, "Wait a few minutes"):
            await self.agent.delete(make_email())
        self.assertGreater(self.now, 60)

    async def test_cancel_interrupts_a_wait(self):
        cancel = Event()

        def refused():
            cancel.set()
            raise http_error()
        self.messages.list.return_value.execute.side_effect = refused
        with self.assertRaises(SiftCancelled):
            await self.agent.get_emails(cancel=cancel)
        self.messages.list.return_value.execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
