"""Personal Gmail adapter using Google's installed-application OAuth flow."""
import base64
import json
import logging
import os
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path
from types import SimpleNamespace

from app.agents import gmail_quota as quota
from app.agents.base import EmailAgent
from app.services import credential_store as store
from app.services.control import check_cancelled

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


class GmailAgent(EmailAgent):
    def __init__(self, client):
        self.client = client
        self.quota = quota.GmailQuota()

    @staticmethod
    def default_client_path():
        from app.parser import parser
        return Path(parser.USER_OPTIONS_DIR) / "gmail-client.json"

    @classmethod
    def client_path(cls, credentials_file=None):
        return Path(credentials_file or os.environ.get("GMAIL_CLIENT_SECRET_FILE")
                    or cls.default_client_path()).expanduser()

    @classmethod
    def save_client_file(cls, source):
        """Validate a chosen client JSON and keep a private copy for future launches."""
        from app.services.journal import write_private_json
        config = cls._client_config(source)
        destination = cls.default_client_path()
        write_private_json(destination, config)
        return destination

    @classmethod
    def _client_config(cls, credentials_file=None):
        path = cls.client_path(credentials_file)
        try:
            with path.open(encoding="utf-8") as source:
                config = json.load(source)
        except OSError as error:
            raise ValueError(
                f"Cannot read Gmail client JSON at {path}. "
                "Use 'Choose Gmail client JSON...' to select the Desktop app "
                "OAuth client downloaded from Google Cloud."
            ) from error
        except (ValueError, UnicodeError) as error:
            raise ValueError(
                "Invalid Gmail client JSON. Download the Desktop app OAuth "
                "client JSON from Google Cloud and select it again."
            ) from error
        installed = config.get("installed") if isinstance(config, dict) else None
        if not isinstance(installed, dict) or "web" in config:
            raise ValueError(
                "Gmail requires a Desktop app OAuth client JSON with an "
                "'installed' section. Create a Desktop app client in Google "
                "Cloud, then download and select its JSON."
            )
        required = ("client_id", "client_secret", "auth_uri", "token_uri")
        missing = [key for key in required
                   if not isinstance(installed.get(key), str) or not installed[key].strip()]
        if missing:
            raise ValueError(
                f"Gmail client JSON is missing: {', '.join(missing)}. "
                "Download the complete Desktop app OAuth client JSON from "
                "Google Cloud and select it again."
            )
        return config

    @classmethod
    def authenticate(cls, credentials_file=None, remember=False):
        from google_auth_oauthlib.flow import InstalledAppFlow

        flow = InstalledAppFlow.from_client_config(cls._client_config(credentials_file), SCOPES)
        credentials = flow.run_local_server(port=0, timeout_seconds=180)
        agent = cls._connect(credentials)
        if remember:
            try:
                store.save_session("gmail", agent.account,
                                   {"authorized_user": json.loads(credentials.to_json())})
            except Exception:
                logging.getLogger(__name__).exception("Could not remember the Gmail login")
        else:
            store.forget_session()
        return agent

    @classmethod
    def restore(cls):
        """Reconnect the remembered Gmail account using its saved refresh token."""
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        data = store.load_session("gmail")
        try:
            credentials = Credentials.from_authorized_user_info(data["authorized_user"], SCOPES)
        except (KeyError, TypeError, ValueError) as error:
            store.forget_session()
            raise store.SavedLoginInvalid("The saved Gmail login is damaged") from error
        try:
            credentials.refresh(Request())
        except RefreshError as error:
            store.forget_session()
            raise store.SavedLoginInvalid(
                "Your saved Gmail login has expired or was revoked") from error
        except TransportError as error:
            raise store.SavedLoginUnavailable(f"Could not reach Google: {error}") from error
        return cls._connect(credentials)

    @classmethod
    def _connect(cls, credentials):
        from googleapiclient.discovery import build

        client = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        try:
            profile = client.users().getProfile(userId="me").execute()
        except Exception:
            client.close()
            raise
        agent = cls(client)
        agent.account = profile["emailAddress"]
        agent.mailbox_key = f"gmail:{profile['emailAddress'].lower()}"
        return agent

    def logout(self):
        store.forget_session()
        if self.client is not None:
            self.client.close()
            self.client = None

    def _messages(self):
        return self.client.users().messages()

    @staticmethod
    def _email(record):
        raw = record["raw"]
        message = BytesParser(policy=policy.default).parsebytes(
            base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        body = message.get_body(preferencelist=("plain", "html"))
        content = body.get_content() if body else ""
        if not isinstance(content, str):
            content = ""
        return SimpleNamespace(
            id=record["id"], subject=str(message.get("Subject", "")),
            from_=SimpleNamespace(email_address=SimpleNamespace(
                address=parseaddr(str(message.get("From", "")))[1])),
            body=SimpleNamespace(content=content),
            received_date_time=datetime.fromtimestamp(
                int(record["internalDate"]) / 1000, timezone.utc),
        )

    async def get_emails(self, received_after=None, max_emails=100, *,
                         oldest_first=False, received_before=None,
                         checkpoint_ids=(), cancel=None, progress=None):
        if max_emails < 1:
            raise ValueError("max_emails must be positive")
        lower = datetime.fromisoformat(received_after.replace("Z", "+00:00")) if received_after else None
        upper = datetime.fromisoformat(received_before.replace("Z", "+00:00")) if received_before else None
        query = []
        # Gmail search has second precision; exact inclusive boundaries are
        # enforced locally against internalDate after fetching each message.
        if lower:
            query.append(f"after:{int(lower.timestamp()) - 1}")
        if upper:
            query.append(f"before:{int(upper.timestamp()) + 1}")
        # Gmail documents newest-first listing. Oldest-first needs every ID page,
        # but only the selected batch needs MIME bodies.
        ids = []
        seen = set(checkpoint_ids)
        emails = []
        page = None
        while True:
            check_cancelled(cancel)
            response = self.quota.execute(self._messages().list(
                userId="me", labelIds=["INBOX"], q=" ".join(query),
                maxResults=500, pageToken=page,
            ), quota.LIST, cancel)
            check_cancelled(cancel)
            candidates = [item["id"] for item in response.get("messages", [])]
            if oldest_first:
                ids.extend(candidates)
            else:
                self._download(candidates, emails, max_emails, lower, upper, seen,
                               cancel, oldest_first, progress)
                if len(emails) >= max_emails:
                    break
            page = response.get("nextPageToken")
            if not page:
                break
        if oldest_first:
            self._download(reversed(ids), emails, min(max_emails, len(ids)), lower, upper,
                           seen, cancel, oldest_first, progress)
        emails.sort(key=lambda email: (email.received_date_time, email.id), reverse=not oldest_first)
        return emails

    def _download(self, candidates, emails, limit, lower, upper, seen, cancel, inclusive, progress):
        """Append in-range messages up to the limit.

        The raw response includes internalDate, so one request covers both the
        exact date check and the body.
        """
        def report(text):
            if progress:
                progress(text, len(emails), limit)

        for message_id in candidates:
            if len(emails) >= limit:
                break
            check_cancelled(cancel)
            if message_id in seen:
                continue
            seen.add(message_id)
            record = self.quota.execute(
                self._messages().get(userId="me", id=message_id, format="raw"),
                quota.GET_RAW, cancel,
                lambda: report("Waiting for Gmail's per-minute limit..."))
            check_cancelled(cancel)
            email = self._email(record)
            date = email.received_date_time
            if lower and (date < lower or (date == lower and not inclusive)):
                continue
            if upper and date > upper:
                continue
            emails.append(email)
            report("Reading emails...")

    supports_unsubscribe = True
    LIST_HEADERS = ["From", "Subject", "List-Unsubscribe", "List-Unsubscribe-Post"]
    HEADER_BATCH = 25

    async def get_list_headers(self, max_messages=500, *, cancel=None, progress=None):
        if max_messages < 1:
            raise ValueError("max_messages must be positive")
        ids, page = [], None
        while len(ids) < max_messages:
            check_cancelled(cancel)
            response = self.quota.execute(self._messages().list(
                userId="me", q="-in:sent -in:drafts -in:chats",
                maxResults=min(500, max_messages - len(ids)), pageToken=page,
            ), quota.LIST, cancel)
            ids.extend(item["id"] for item in response.get("messages", []))
            page = response.get("nextPageToken")
            if not page:
                break
        ids = ids[:max_messages]
        records = {}
        for start in range(0, len(ids), self.HEADER_BATCH):
            check_cancelled(cancel)
            chunk = ids[start:start + self.HEADER_BATCH]
            failed = []

            def received(request_id, response, exception):
                if exception is None:
                    records[request_id] = response
                else:
                    failed.append(request_id)

            batch = self.client.new_batch_http_request(callback=received)
            for message_id in chunk:
                batch.add(self._metadata_request(message_id), request_id=message_id)
            waiting = (lambda: progress("Waiting for Gmail's per-minute limit...", start, len(ids))
                       ) if progress else None
            self.quota.spend(len(chunk) * quota.GET_METADATA, cancel, waiting)
            batch.execute()
            # Reads are safe to repeat; retry rate-limited items one at a time.
            for message_id in failed:
                check_cancelled(cancel)
                records[message_id] = self.quota.execute(
                    self._metadata_request(message_id), quota.GET_METADATA, cancel, waiting)
            if progress:
                progress("Scanning for mailing lists...", min(start + len(chunk), len(ids)), len(ids))
        return [self._list_header_record(records[message_id]) for message_id in ids]

    def _metadata_request(self, message_id):
        return self._messages().get(
            userId="me", id=message_id, format="metadata",
            metadataHeaders=self.LIST_HEADERS, fields="id,internalDate,payload/headers")

    @staticmethod
    def _list_header_record(record):
        headers = {}
        for header in record.get("payload", {}).get("headers", []):
            headers.setdefault(header.get("name", "").lower(), header.get("value", ""))
        name, address = parseaddr(headers.get("from", ""))
        return SimpleNamespace(
            id=record["id"], sender=address.lower(), name=name,
            subject=headers.get("subject", ""),
            received=datetime.fromtimestamp(int(record["internalDate"]) / 1000, timezone.utc),
            list_unsubscribe=headers.get("list-unsubscribe", ""),
            list_unsubscribe_post=headers.get("list-unsubscribe-post", ""),
        )

    async def send_unsubscribe_email(self, address, subject, body):
        from email.message import EmailMessage
        message = EmailMessage()
        message["To"] = address
        message["Subject"] = subject
        message.set_content(body)
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        return self.quota.execute(
            self._messages().send(userId="me", body={"raw": raw}), quota.SEND)

    def _list_labels(self):
        return self.quota.execute(self.client.users().labels().list(userId="me"),
                                  quota.LABELS).get("labels", [])

    async def list_destinations(self):
        labels = self._list_labels()
        self._labels = labels
        return {"Archive": "archive", **{label["name"]: label["id"] for label in labels
                                          if label.get("type") == "user"}}

    async def close(self):
        # Ending the app session keeps any remembered login.
        if self.client is not None:
            self.client.close()
            self.client = None

    async def delete(self, email):
        return self.quota.execute(
            self._messages().trash(userId="me", id=email.id), quota.TRASH)

    async def move(self, email, destination):
        if destination.lower() == "archive":
            added = []
        else:
            labels = getattr(self, "_labels", None)
            if labels is None:
                labels = self._list_labels()
            label = next((label for label in labels
                          if label["id"] == destination or label["name"] == destination), None)
            if label is None:
                raise ValueError(f"Gmail label does not exist: {destination}")
            if label["id"] == "INBOX":
                return self._modify(email, ["INBOX"], [])
            if label.get("type") == "system":
                raise ValueError("Choose a Gmail user label or archive")
            added = [label["id"]]
        return self._modify(email, added, ["INBOX"])

    def _modify(self, email, added, removed):
        return self.quota.execute(self._messages().modify(userId="me", id=email.id, body={
            "addLabelIds": added, "removeLabelIds": removed,
        }), quota.MODIFY)

    async def mark(self, email, kind, value):
        value = value.lower()
        if kind == "Read" and value in {"read", "unread"}:
            return self._modify(email, ["UNREAD"] if value == "unread" else [],
                                ["UNREAD"] if value == "read" else [])
        if kind == "Importance" and value in {"high", "normal", "low"}:
            return self._modify(email, ["IMPORTANT"] if value == "high" else [],
                                [] if value == "high" else ["IMPORTANT"])
        raise ValueError(f"Unsupported mark: {kind} {value}")
