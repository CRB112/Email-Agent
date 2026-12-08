"""Remembered logins: encrypted storage, silent restore, and forgetting on logout."""
import json
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from azure.identity import AuthenticationRecord, AuthenticationRequiredError

from app.agents.gmail import GmailAgent
from app.microsoftGraph import email as graph
from app.pages.login_page import LoginPage
from app.parser import parser
from app.services import credential_store as store


class MemoryKeyring:
    def __init__(self, fail=False):
        self.values = {}
        self.fail = fail

    def get_password(self, service, user):
        if self.fail:
            raise RuntimeError("keyring is locked")
        return self.values.get((service, user))

    def set_password(self, service, user, value):
        if self.fail:
            raise RuntimeError("keyring is locked")
        self.values[(service, user)] = value


class StoreCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        patcher = patch.object(parser, "USER_OPTIONS_DIR", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.keyring = MemoryKeyring()
        patcher = patch.object(store, "_keyring", return_value=self.keyring)
        patcher.start()
        self.addCleanup(patcher.stop)


class CredentialStoreTests(StoreCase):
    def test_round_trip_is_encrypted_private_and_keyed_by_keyring(self):
        store.save_session("gmail", "me@example.com", {"refresh_token": "very-secret"})
        secret = (self.dir / "session.bin").read_bytes()
        self.assertNotIn(b"very-secret", secret)
        self.assertEqual(stat.S_IMODE((self.dir / "session.bin").stat().st_mode), 0o600)
        self.assertFalse((self.dir / "session.key").exists())
        self.assertEqual(len(self.keyring.values), 1)
        self.assertEqual(store.saved_session_info()["account"], "me@example.com")
        self.assertNotIn("very-secret", (self.dir / "session.json").read_text())
        self.assertEqual(store.load_session("gmail"), {"refresh_token": "very-secret"})
        self.assertEqual(store.storage_description(), "your system keyring")

    def test_without_keyring_uses_private_key_file(self):
        with patch.object(store, "_keyring", return_value=None):
            store.save_session("microsoft", "me@outlook.com", {"cache": "x"})
            key = self.dir / "session.key"
            self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
            self.assertEqual(store.load_session("microsoft"), {"cache": "x"})
            self.assertIn("private file", store.storage_description())
        # Once the keyring works again, the next save moves the key into it.
        store.save_session("microsoft", "me@outlook.com", {"cache": "y"})
        self.assertFalse(key.exists())
        self.assertEqual(store.load_session("microsoft"), {"cache": "y"})

    def test_locked_keyring_keeps_the_session_for_later(self):
        store.save_session("gmail", "me@example.com", {"a": 1})
        self.keyring.fail = True
        with self.assertRaises(store.SavedLoginUnavailable):
            store.load_session("gmail")
        self.assertIsNotNone(store.saved_session_info())

    def test_undecryptable_or_wrong_provider_session_is_invalid(self):
        store.save_session("gmail", "me@example.com", {"a": 1})
        with self.assertRaises(store.SavedLoginInvalid):
            store.load_session("microsoft")
        (self.dir / "session.bin").write_bytes(b"garbage")
        with self.assertRaises(store.SavedLoginInvalid):
            store.load_session("gmail")
        self.assertIsNone(store.saved_session_info())

    def test_forget_removes_session_files(self):
        store.save_session("gmail", "me@example.com", {"a": 1})
        store.forget_session()
        self.assertIsNone(store.saved_session_info())
        self.assertFalse((self.dir / "session.bin").exists())


class GmailRememberTests(StoreCase):
    def credentials(self):
        credentials = Mock()
        credentials.to_json.return_value = json.dumps({
            "client_id": "id", "client_secret": "secret", "refresh_token": "refresh",
            "token_uri": "https://oauth2.googleapis.com/token"})
        return credentials

    def connected(self, credentials):
        agent = GmailAgent(Mock())
        agent.account = "Me@Example.com"
        agent.mailbox_key = "gmail:me@example.com"
        return agent

    def test_login_with_remember_saves_refresh_token(self):
        with patch.object(GmailAgent, "_client_config", return_value={}), \
             patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_config") as flow, \
             patch.object(GmailAgent, "_connect", side_effect=self.connected):
            flow.return_value.run_local_server.return_value = self.credentials()
            GmailAgent.authenticate("/client.json", remember=True)
        self.assertEqual(store.saved_session_info()["account"], "Me@Example.com")
        self.assertEqual(store.load_session("gmail")["authorized_user"]["refresh_token"], "refresh")

    def test_login_without_remember_forgets_previous_session(self):
        store.save_session("gmail", "old@example.com", {"authorized_user": {}})
        with patch.object(GmailAgent, "_client_config", return_value={}), \
             patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_config") as flow, \
             patch.object(GmailAgent, "_connect", side_effect=self.connected):
            flow.return_value.run_local_server.return_value = self.credentials()
            GmailAgent.authenticate("/client.json", remember=False)
        self.assertIsNone(store.saved_session_info())

    def test_restore_refreshes_without_browser(self):
        store.save_session("gmail", "me@example.com", {"authorized_user": json.loads(self.credentials().to_json())})
        with patch("google.oauth2.credentials.Credentials.refresh") as refresh, \
             patch("google_auth_oauthlib.flow.InstalledAppFlow.run_local_server") as browser, \
             patch.object(GmailAgent, "_connect", side_effect=self.connected) as connect:
            agent = GmailAgent.restore()
        refresh.assert_called_once()
        browser.assert_not_called()
        self.assertEqual(connect.call_args.args[0].refresh_token, "refresh")
        self.assertEqual(agent.mailbox_key, "gmail:me@example.com")

    def test_revoked_token_forgets_but_network_error_keeps(self):
        from google.auth.exceptions import RefreshError, TransportError
        store.save_session("gmail", "me@example.com", {"authorized_user": json.loads(self.credentials().to_json())})
        with patch("google.oauth2.credentials.Credentials.refresh", side_effect=TransportError("offline")):
            with self.assertRaises(store.SavedLoginUnavailable):
                GmailAgent.restore()
        self.assertIsNotNone(store.saved_session_info())
        with patch("google.oauth2.credentials.Credentials.refresh", side_effect=RefreshError("invalid_grant")):
            with self.assertRaises(store.SavedLoginInvalid):
                GmailAgent.restore()
        self.assertIsNone(store.saved_session_info())

    def test_logout_forgets_but_closing_the_app_keeps(self):
        import asyncio
        store.save_session("gmail", "me@example.com", {"authorized_user": {}})
        asyncio.run(GmailAgent(Mock()).close())
        self.assertIsNotNone(store.saved_session_info())
        GmailAgent(Mock()).logout()
        self.assertIsNone(store.saved_session_info())


def make_record(username="me@outlook.com"):
    return AuthenticationRecord("tenant", graph.CLIENT_ID, "login.microsoftonline.com", "home-id", username)


class FakeCredential:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.token_error = None
        FakeCredential.instances.append(self)

    def authenticate(self, *, scopes, enable_cae=False):
        # Simulate MSAL storing tokens in the provided cache.
        self.kwargs["_cae_cache"].add({
            "client_id": graph.CLIENT_ID, "scope": scopes,
            "token_endpoint": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
            "response": {"access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                         "token_type": "Bearer"}})
        return make_record()

    def get_token(self, *scopes, enable_cae=False):
        if self.token_error:
            raise self.token_error

    def close(self):
        self.closed = True


class MicrosoftRememberTests(StoreCase):
    def setUp(self):
        super().setUp()
        FakeCredential.instances = []
        patcher = patch.object(graph, "InteractiveBrowserCredential", FakeCredential)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(graph, "_client", side_effect=lambda credential, record: SimpleNamespace(
            credential=credential, record=record))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_login_with_remember_saves_record_and_token_cache(self):
        graph.authenticate(remember=True)
        credential = FakeCredential.instances[0]
        self.assertTrue(credential.kwargs["disable_automatic_authentication"])
        saved = store.load_session("microsoft")
        self.assertEqual(AuthenticationRecord.deserialize(saved["record"]).username, "me@outlook.com")
        self.assertIn("rt", saved["cache"])
        self.assertEqual(store.saved_session_info()["account"], "me@outlook.com")

    def test_restore_uses_saved_cache_silently(self):
        graph.authenticate(remember=True)
        client = graph.restore()
        credential = FakeCredential.instances[-1]
        self.assertEqual(credential.kwargs["authentication_record"].username, "me@outlook.com")
        self.assertTrue(credential.kwargs["disable_automatic_authentication"])
        self.assertIn("rt", credential.kwargs["_cae_cache"].serialize())
        self.assertIs(client.credential, credential)

    def test_refreshed_tokens_are_saved_again(self):
        graph.authenticate(remember=True)
        graph.restore()
        cache = FakeCredential.instances[-1].kwargs["_cae_cache"]
        cache.add({"client_id": graph.CLIENT_ID, "scope": graph.SCOPES,
                   "token_endpoint": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
                   "response": {"access_token": "at2", "refresh_token": "rt2", "expires_in": 3600,
                                "token_type": "Bearer"}})
        self.assertIn("rt2", store.load_session("microsoft")["cache"])

    def test_expired_login_is_forgotten_and_network_failure_kept(self):
        graph.authenticate(remember=True)
        with patch.object(FakeCredential, "get_token", side_effect=RuntimeError("connection refused")):
            with self.assertRaises(store.SavedLoginUnavailable):
                graph.restore()
        self.assertIsNotNone(store.saved_session_info())
        self.assertTrue(FakeCredential.instances[-1].closed)
        with patch.object(FakeCredential, "get_token", side_effect=AuthenticationRequiredError(graph.SCOPES)):
            with self.assertRaises(store.SavedLoginInvalid):
                graph.restore()
        self.assertIsNone(store.saved_session_info())

    def test_changed_app_registration_discards_saved_login(self):
        graph.authenticate(remember=True)
        with patch.object(graph, "CLIENT_ID", "other-app"):
            with self.assertRaises(store.SavedLoginInvalid):
                graph.restore()
        self.assertIsNone(store.saved_session_info())

    def test_logout_forgets(self):
        graph.authenticate(remember=True)
        graph.logout()
        self.assertIsNone(store.saved_session_info())


class AzureCacheHookTests(unittest.TestCase):
    def test_real_credential_uses_the_supplied_cae_cache(self):
        # Guards the private azure-identity hook if the SDK is upgraded.
        cache = graph.SavingTokenCache()
        credential = graph.InteractiveBrowserCredential(_cae_cache=cache, disable_automatic_authentication=True)
        try:
            self.assertIs(credential._cae_cache, cache)
            self.assertTrue(cache)
        finally:
            credential.close()


class LoginPageRestoreTests(StoreCase):
    def page(self):
        page = SimpleNamespace(
            controller=SimpleNamespace(closing=False, worker=Mock()),
            login_button=Mock(), gmail_button=Mock(), gmail_setup_button=Mock(),
            continue_button=Mock(), status=Mock(), restore_attempted=False,
            after_idle=lambda callback: callback(), _logged_in=Mock(),
        )
        page.login_button.instate.return_value = False
        for name in ("_buttons", "_set_busy", "_show_continue", "restore", "_restore_failed"):
            setattr(page, name, getattr(LoginPage, name).__get__(page))
        return page

    def test_launch_restores_saved_login_once(self):
        store.save_session("gmail", "me@example.com", {"authorized_user": {}})
        page = self.page()
        LoginPage.on_show(page)
        LoginPage.on_show(page)
        page.controller.worker.submit.assert_called_once()
        self.assertIn("Continue as me@example.com", page.continue_button.config.call_args_list[0].kwargs["text"])
        with patch.object(GmailAgent, "restore", return_value="agent") as restore:
            page.controller.worker.submit.call_args.args[0](Mock())
        restore.assert_called_once_with()

    def test_no_saved_login_shows_normal_buttons(self):
        page = self.page()
        LoginPage.on_show(page)
        page.controller.worker.submit.assert_not_called()
        page.continue_button.pack_forget.assert_called()

    def test_expired_login_asks_to_log_in_again(self):
        page = self.page()
        LoginPage._restore_failed(page, store.SavedLoginInvalid("Your saved Gmail login has expired"))
        self.assertIn("Please log in again", page.status.config.call_args.kwargs["text"])
        page.login_button.config.assert_called_with(state="normal")


if __name__ == "__main__":
    unittest.main()
