import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.agents.gmail import GmailAgent
from app.pages.login_page import LoginPage


class GmailConfigurationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "client.json"
        self.config = {"installed": {
            "client_id": "test-client", "client_secret": "test-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }}

    def write(self, config):
        self.path.write_text(json.dumps(config), encoding="utf-8")

    def test_missing_file_explains_how_to_configure_gmail(self):
        with patch("google_auth_oauthlib.flow.InstalledAppFlow.run_local_server") as browser:
            with self.assertRaisesRegex(ValueError, "Choose Gmail client JSON"):
                GmailAgent.authenticate(self.path)
        browser.assert_not_called()

    def test_invalid_client_is_rejected_before_opening_browser(self):
        cases = [
            ([], "Desktop app"),
            ({"web": self.config["installed"]}, "Desktop app"),
            ({"installed": None}, "Desktop app"),
            ({"installed": self.config["installed"], "web": {}}, "Desktop app"),
            ({"installed": {"client_id": "test-client"}}, "client_secret, auth_uri, token_uri"),
        ]
        for config, message in cases:
            with self.subTest(config=config):
                self.write(config)
                with patch("google_auth_oauthlib.flow.InstalledAppFlow.run_local_server") as browser:
                    with self.assertRaisesRegex(ValueError, message):
                        GmailAgent.authenticate(self.path)
                browser.assert_not_called()

    def test_missing_or_empty_oauth_fields_are_reported_by_name(self):
        for field in self.config["installed"]:
            for value in (None, "", "  ", 123):
                with self.subTest(field=field, value=value):
                    config = {"installed": {**self.config["installed"], field: value}}
                    self.write(config)
                    with self.assertRaisesRegex(ValueError, f"missing: {field}"):
                        GmailAgent._client_config(self.path)

    def test_malformed_json_and_encoding_have_actionable_errors(self):
        for data in (b"not json", b"\xff"):
            with self.subTest(data=data):
                self.path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "Invalid Gmail client JSON"):
                    GmailAgent._client_config(self.path)

    def test_environment_path_and_explicit_selection(self):
        self.write(self.config)
        with patch.dict(os.environ, {"GMAIL_CLIENT_SECRET_FILE": str(self.path)}):
            self.assertEqual(GmailAgent._client_config(), self.config)
        with patch.dict(os.environ, {"GMAIL_CLIENT_SECRET_FILE": "/missing/client.json"}):
            self.assertEqual(GmailAgent._client_config(self.path), self.config)

    def test_default_path_is_in_the_settings_folder(self):
        from app.parser import parser
        with patch.object(parser, "USER_OPTIONS_DIR", self.path.parent), \
             patch.dict(os.environ, {}, clear=True):
            (self.path.parent / "gmail-client.json").write_text(json.dumps(self.config), encoding="utf-8")
            self.assertEqual(GmailAgent._client_config(), self.config)

    def test_saving_a_chosen_client_keeps_a_private_validated_copy(self):
        from app.parser import parser
        self.write(self.config)
        saved_dir = self.path.parent / "settings"
        with patch.object(parser, "USER_OPTIONS_DIR", saved_dir):
            saved = GmailAgent.save_client_file(self.path)
            self.assertEqual(saved, saved_dir / "gmail-client.json")
            self.assertEqual(json.loads(saved.read_text()), self.config)
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            self.write({"web": {}})
            with self.assertRaisesRegex(ValueError, "Desktop app"):
                GmailAgent.save_client_file(self.path)
            self.assertEqual(json.loads(saved.read_text()), self.config)


class GmailLoginSetupTests(unittest.TestCase):
    def setUp(self):
        self.page = SimpleNamespace(
            controller=SimpleNamespace(closing=False, worker=Mock()),
            login_button=Mock(), gmail_button=Mock(), gmail_setup_button=Mock(),
            status=Mock(), gmail_credentials_file=None, continue_button=Mock(),
            _show_continue=Mock(),
        )
        self.page._buttons = lambda: LoginPage._buttons(self.page)
        self.page._set_busy = lambda busy: LoginPage._set_busy(self.page, busy)
        self.page.login_button.instate.return_value = False

    def test_select_client_file_and_cancel_preserves_selection(self):
        self.page._update_gmail_hint = Mock()
        with patch.object(GmailAgent, "save_client_file", return_value=Path("/saved/gmail-client.json")) as save, \
             patch("app.pages.login_page.filedialog.askopenfilename",
                   side_effect=["/tmp/selected-client.json", ""]):
            LoginPage.choose_gmail_client(self.page)
            save.assert_called_once_with("/tmp/selected-client.json")
            self.assertEqual(self.page.gmail_credentials_file, "/saved/gmail-client.json")
            LoginPage.choose_gmail_client(self.page)
            self.assertEqual(self.page.gmail_credentials_file, "/saved/gmail-client.json")

    def test_invalid_selection_is_rejected_with_reason(self):
        with patch.object(GmailAgent, "save_client_file", side_effect=ValueError("needs Desktop app")), \
             patch("app.pages.login_page.filedialog.askopenfilename", return_value="/tmp/web.json"):
            LoginPage.choose_gmail_client(self.page)
        self.assertIsNone(self.page.gmail_credentials_file)
        self.assertIn("needs Desktop app", self.page.status.config.call_args.kwargs["text"])

    def test_cannot_change_client_during_login(self):
        self.page.login_button.instate.return_value = True
        with patch("app.pages.login_page.filedialog.askopenfilename") as choose:
            LoginPage.choose_gmail_client(self.page)
        choose.assert_not_called()

    def test_failed_login_allows_selecting_a_replacement_client(self):
        LoginPage._login_failed(self.page, ValueError("Missing auth_uri"))
        for button in (self.page.login_button, self.page.gmail_button, self.page.gmail_setup_button):
            button.config.assert_called_once_with(state="normal")
        self.assertIn("Missing auth_uri", self.page.status.config.call_args.kwargs["text"])
