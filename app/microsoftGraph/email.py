from pathlib import Path
import logging
import os
from app.services.control import check_cancelled
from app.agents.base import next_checkpoint
from app.services import credential_store as store

import msal
from azure.identity import AuthenticationRecord, AuthenticationRequiredError, InteractiveBrowserCredential
from msgraph import GraphServiceClient
from msgraph.graph_request_adapter import GraphRequestAdapter, options as GRAPH_MIDDLEWARE_OPTIONS
from msgraph_core import GraphClientFactory
from kiota_authentication_azure.azure_identity_authentication_provider import AzureIdentityAuthenticationProvider
from kiota_http.middleware.options import RetryHandlerOption
from msgraph.generated.users.item.mail_folders.item.messages.messages_request_builder import (
    MessagesRequestBuilder,
)


SCOPES = ["Mail.ReadWrite"]
ENABLE_CAE = True
MAX_EMAILS = 100
AUTH_RECORD_FILE = Path.home() / ".email-sifting-auth.json"
REDIRECT_URI = "http://localhost:8400"

CLIENT_ID = os.environ.get("MICROSOFT_CLIENT_ID", "4b454fd8-c82e-4595-b8c6-7a960fd2c4ae")
TENANT_ID = os.environ.get("MICROSOFT_TENANT_ID", "common")


log = logging.getLogger(__name__)


def logout():
    AUTH_RECORD_FILE.unlink(missing_ok=True)
    store.forget_session()


class SavingTokenCache(msal.SerializableTokenCache):
    """MSAL cache that re-saves the remembered session after each change.

    MSAL calls add() after every token acquisition or refresh, and modify()
    (possibly nested inside add) when tokens are updated or removed.
    """

    def __init__(self, on_change=None):
        super().__init__()
        self.on_change = on_change
        self._depth = 0

    def add(self, event, **kwargs):
        self._depth += 1
        try:
            return super().add(event, **kwargs)
        finally:
            self._finish()

    def modify(self, credential_type, old_entry, new_key_value_pairs=None):
        self._depth += 1
        try:
            return super().modify(credential_type, old_entry, new_key_value_pairs)
        finally:
            self._finish()

    def _finish(self):
        self._depth -= 1
        if self._depth or not self.has_state_changed or self.on_change is None:
            return
        try:
            self.on_change(self.serialize())
            self.has_state_changed = False
        except Exception:
            # A failed save only costs a future login; never break mail requests.
            log.exception("Could not save the Microsoft login")


def _saver(record):
    serialized_record = record.serialize()

    def save(serialized_cache):
        store.save_session("microsoft", record.username or "Microsoft account", {
            "client_id": CLIENT_ID, "tenant_id": TENANT_ID,
            "record": serialized_record, "cache": serialized_cache,
        })
    return save


def _credential(**kwargs):
    return InteractiveBrowserCredential(
        client_id=CLIENT_ID,
        tenant_id=TENANT_ID,
        redirect_uri=REDIRECT_URI,
        timeout=180,
        # Never open a browser except from an explicit login click.
        disable_automatic_authentication=True,
        **kwargs,
    )


def authenticate(remember=False):
    # Without remember, tokens live only in memory for this session. With it,
    # the MSAL cache is saved encrypted (see app.services.credential_store).
    cache = SavingTokenCache()
    credential = _credential(_cae_cache=cache)

    try:
        authentication_record = credential.authenticate(scopes=SCOPES, enable_cae=ENABLE_CAE)
    except Exception:
        credential.close()
        raise
    if remember:
        try:
            cache.on_change = _saver(authentication_record)
            cache.on_change(cache.serialize())
        except Exception:
            log.exception("Could not remember the Microsoft login")
    else:
        store.forget_session()
    return _client(credential, authentication_record)


def restore():
    """Reconnect the remembered Microsoft account without opening a browser."""
    data = store.load_session("microsoft")
    if data.get("client_id") != CLIENT_ID or data.get("tenant_id") != TENANT_ID:
        store.forget_session()
        raise store.SavedLoginInvalid("The app registration changed since the saved login")
    try:
        record = AuthenticationRecord.deserialize(data["record"])
        cache = SavingTokenCache()
        cache.deserialize(data["cache"])
    except (KeyError, TypeError, ValueError) as error:
        store.forget_session()
        raise store.SavedLoginInvalid("The saved Microsoft login is damaged") from error
    cache.on_change = _saver(record)
    credential = _credential(authentication_record=record, _cae_cache=cache)
    try:
        credential.get_token(*SCOPES, enable_cae=ENABLE_CAE)
    except AuthenticationRequiredError as error:
        credential.close()
        store.forget_session()
        raise store.SavedLoginInvalid("Your saved Microsoft login has expired") from error
    except Exception as error:
        credential.close()
        if "invalid_grant" in str(error):
            store.forget_session()
            raise store.SavedLoginInvalid("Your saved Microsoft login was revoked or expired") from error
        raise store.SavedLoginUnavailable(f"Could not reach Microsoft: {error}") from error
    return _client(credential, record)


def _client(credential, authentication_record):
    retry = RetryHandlerOption(max_retries=0)
    # Supplying a custom HTTP client bypasses GraphRequestAdapter's defaults.
    # Preserve its /users/me-token-to-replace -> /me rewrite and telemetry.
    middleware_options = {**GRAPH_MIDDLEWARE_OPTIONS, retry.get_key(): retry}
    http_client = GraphClientFactory.create_with_default_middleware(options=middleware_options)
    auth_provider = AzureIdentityAuthenticationProvider(credential, scopes=SCOPES, is_cae_enabled=ENABLE_CAE)
    adapter = GraphRequestAdapter(auth_provider, client=http_client)
    client = GraphServiceClient(request_adapter=adapter)
    client.email_sifting_credential = credential
    client.email_sifting_http_client = http_client
    client.email_sifting_mailbox_key = f"microsoft:{authentication_record.home_account_id}"
    client.email_sifting_account = getattr(authentication_record, "username", None) or "Microsoft account"
    return client


async def getEmails(
    graph_client, received_after=None, max_emails=MAX_EMAILS, *,
    oldest_first=False, received_before=None, checkpoint_ids=(), cancel=None,
):
    filters = []
    if received_after:
        operator = "ge" if oldest_first else "gt"
        filters.append(f"receivedDateTime {operator} {received_after}")
    if received_before:
        filters.append(f"receivedDateTime le {received_before}")

    query = MessagesRequestBuilder.MessagesRequestBuilderGetQueryParameters(
        top=min(max_emails, 1000),
        orderby=["receivedDateTime asc" if oldest_first else "receivedDateTime desc"],
        filter=" and ".join(filters) or None,
    )
    request_configuration = (
        MessagesRequestBuilder.MessagesRequestBuilderGetRequestConfiguration(
            query_parameters=query
        )
    )
    request_configuration.headers.add(
        "Prefer",
        'outlook.body-content-type="text", IdType="ImmutableId"',
    )

    builder = graph_client.me.mail_folders.by_mail_folder_id(
        "inbox"
    ).messages
    emails = []
    seen_ids = set(checkpoint_ids)
    while True:
        check_cancelled(cancel)
        messages = await builder.get(request_configuration=request_configuration)
        check_cancelled(cancel)
        for email in messages.value or []:
            if email.id in seen_ids:
                continue
            emails.append(email)
            seen_ids.add(email.id)
            if len(emails) >= max_emails:
                return emails
        if not messages.odata_next_link:
            return emails
        builder = builder.with_url(messages.odata_next_link)
