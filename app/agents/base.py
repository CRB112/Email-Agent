"""Provider contract used by the rule engine and sifting service."""
from abc import ABC, abstractmethod


class EmailAgent(ABC):
    mailbox_key = None
    account = None  # Display name of the signed-in mailbox, if known.

    async def close(self):
        """Release session resources without forgetting the account."""

    async def list_destinations(self):
        """Return a mapping of display names to provider destination IDs."""
        raise NotImplementedError("This provider cannot list destinations")

    supports_unsubscribe = False

    async def get_list_headers(self, max_messages=500, *, cancel=None, progress=None):
        """Return newest messages' sender, subject, date and List-Unsubscribe headers."""
        raise NotImplementedError("This provider cannot scan for mailing lists yet")

    async def send_unsubscribe_email(self, address, subject, body):
        """Send a plain-text unsubscribe request from the signed-in account."""
        raise NotImplementedError("This provider cannot send unsubscribe emails yet")

    async def validate_destinations(self, destinations):
        available = await self.list_destinations()
        unknown = set(destinations) - set(available) - set(available.values())
        if unknown:
            raise ValueError("Unknown destination(s): " + ", ".join(sorted(unknown)))

    @classmethod
    @abstractmethod
    def authenticate(cls):
        """Return a connected agent; called on the worker thread."""

    @classmethod
    def restore(cls):
        """Reconnect a remembered login without user interaction (worker thread)."""
        raise NotImplementedError("This provider cannot remember logins")

    @abstractmethod
    def logout(self):
        """Remove saved authentication."""

    @abstractmethod
    async def get_emails(self, received_after=None, max_emails=100, *,
                         oldest_first=False, received_before=None,
                         checkpoint_ids=(), cancel=None, progress=None):
        """Return inbox messages sorted by received_date_time, up to the limit.

        A slow provider may call progress(text, done, total) while downloading.

        Messages expose id, subject, from_.email_address.address, body.content,
        and a UTC received_date_time. Oldest-first includes the lower timestamp
        boundary, excluding checkpoint IDs. The upper boundary is inclusive.
        """

    @abstractmethod
    async def delete(self, email):
        """Delete using the provider's normal delete operation."""

    @abstractmethod
    async def move(self, email, destination):
        """Move the message and update its ID if necessary."""

    @abstractmethod
    async def mark(self, email, kind, value):
        """Set Read/Unread or High/Normal/Low importance."""


def next_checkpoint(emails, previous_at, previous_ids, run_started_at):
    if not emails:
        return run_started_at, []
    boundary = emails[-1].received_date_time.isoformat().replace("+00:00", "Z")
    ids = set(previous_ids) if boundary == previous_at else set()
    ids.update(email.id for email in emails
               if email.received_date_time == emails[-1].received_date_time)
    return boundary, sorted(ids)
