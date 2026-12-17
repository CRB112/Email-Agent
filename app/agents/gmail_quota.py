"""Keep Gmail API use inside Google's per-user, per-minute quota."""
import json
import random
import time
from collections import deque

from app.services.control import check_cancelled

# https://developers.google.com/workspace/gmail/api/reference/quota (May 2026):
# each user gets 6,000 units per minute per project.
LIST, GET_METADATA, GET_RAW, MODIFY, TRASH, SEND, LABELS = 5, 20, 60, 5, 20, 100, 1
BUDGET = 5400  # Headroom for a second window or requests made before a restart.
WINDOW = 61
RETRIES = 6  # Waits of 1, 2, 4, 8, 16 and 32 seconds outlast a one-minute window.
RATE_LIMIT_REASONS = {"rateLimitExceeded", "userRateLimitExceeded"}


class GmailRateLimited(RuntimeError):
    """Gmail kept refusing requests for longer than its one-minute window."""


def is_rate_limited(error):
    """True only when Gmail refused the request unprocessed, so repeating it is safe."""
    if error.resp.status == 429:
        return True
    if error.resp.status != 403:
        return False
    try:
        errors = json.loads(error.content)["error"]["errors"]
        return any(item.get("reason") in RATE_LIMIT_REASONS for item in errors)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


class GmailQuota:
    def __init__(self):
        self._spent = deque()

    @staticmethod
    def wait(seconds, cancel=None):
        if cancel is None:
            time.sleep(seconds)
        else:
            cancel.wait(seconds)
            check_cancelled(cancel)

    def spend(self, units, cancel=None, waiting=None):
        """Reserve units, first waiting for earlier requests to leave the window."""
        while True:
            now = time.monotonic()
            while self._spent and now - self._spent[0][0] >= WINDOW:
                self._spent.popleft()
            excess = sum(cost for _, cost in self._spent) + units - BUDGET
            if excess <= 0 or not self._spent:
                self._spent.append((now, units))
                return
            for sent, cost in self._spent:
                excess -= cost
                if excess <= 0:
                    break
            if waiting:
                waiting()
            self.wait(max(sent + WINDOW - now, 0.01), cancel)

    def execute(self, request, units, cancel=None, waiting=None):
        from googleapiclient.errors import HttpError

        for attempt in range(RETRIES + 1):
            # Refused requests count toward the quota too.
            self.spend(units, cancel, waiting)
            try:
                return request.execute()
            except HttpError as error:
                if not is_rate_limited(error):
                    raise
                if attempt == RETRIES:
                    raise GmailRateLimited(
                        "Gmail is still limiting requests after a minute of retries. "
                        "Wait a few minutes, then try again") from error
            if waiting:
                waiting()
            self.wait(2 ** attempt + random.random(), cancel)
