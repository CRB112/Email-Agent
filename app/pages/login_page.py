"""Mailbox provider login page."""

import tkinter as tk
from tkinter import filedialog

import ttkbootstrap as ttk

from app.agents.microsoft import MicrosoftGraphAgent
from app.agents.gmail import GmailAgent
from app.parser.parser import loadUserOptions, saveUserOptions
from app.services import credential_store

authenticate = MicrosoftGraphAgent.authenticate
PROVIDERS = {"microsoft": MicrosoftGraphAgent, "gmail": GmailAgent}
PROVIDER_NAMES = {"microsoft": "Microsoft", "gmail": "Gmail"}


class LoginPage(ttk.Frame):
    def __init__(self, parent, controller):
        super().__init__(parent)
        self.controller = controller
        self.gmail_credentials_file = None
        self.restore_attempted = False
        try:
            remember = loadUserOptions().get("remember_login", True)
        except Exception:
            remember = True
        self.remember = tk.BooleanVar(value=remember)

        card = ttk.Frame(self, padding=40)
        card.place(relx=0.5, rely=0.5, anchor="center")

        ttk.Label(
            card,
            text="Email Sifting Agent",
            font=("Mouldy Cheese", 30),
            bootstyle="primary",
        ).pack(pady=(0, 10))

        ttk.Label(
            card,
            text="Connect your email account.",
            font=("TkDefaultFont", 11),
            bootstyle="secondary",
        ).pack(pady=(0, 28))

        self.login_button = ttk.Button(
            card,
            text="Log in with Microsoft",
            command=self.login,
            bootstyle="primary",
            padding=(24, 10),
        )
        self.login_button.pack(fill="x")

        self.gmail_button = ttk.Button(
            card, text="Log in with Gmail", command=self.login_gmail,
            bootstyle="info", padding=(24, 10),
        )
        self.gmail_button.pack(fill="x", pady=(10, 0))

        self.gmail_setup_button = ttk.Button(
            card, text="Choose Gmail client JSON...", command=self.choose_gmail_client,
            bootstyle="info-link",
        )
        self.gmail_setup_button.pack(pady=(8, 0))
        self.gmail_hint = ttk.Label(card, text="", bootstyle="secondary", wraplength=420, justify="center")
        self.gmail_hint.pack()
        self._update_gmail_hint()

        ttk.Checkbutton(
            card, text="Stay signed in on this computer", variable=self.remember,
            command=self._remember_changed, bootstyle="round-toggle",
        ).pack(pady=(16, 0))

        self.continue_button = ttk.Button(
            card, text="", command=self.restore, bootstyle="success", padding=(24, 10),
        )

        self.status = ttk.Label(
            card,
            text="",
            wraplength=420,
            justify="center",
            bootstyle="secondary",
        )
        self.status.pack(pady=(18, 0))

    def on_show(self):
        self.status.config(text="")
        self._show_continue()
        # Reconnect the remembered account automatically on launch only; after
        # a failure or a fresh logout the user chooses what to do next.
        if not self.restore_attempted and credential_store.saved_session_info():
            self.restore_attempted = True
            self.after_idle(self.restore)

    def _buttons(self):
        return (self.login_button, self.gmail_button, self.gmail_setup_button, self.continue_button)

    def _set_busy(self, busy):
        for button in self._buttons():
            button.config(state="disabled" if busy else "normal")

    def _show_continue(self):
        info = credential_store.saved_session_info()
        if info:
            name = PROVIDER_NAMES[info["provider"]]
            self.continue_button.config(text=f"Continue as {info.get('account') or name} ({name})")
            self.continue_button.pack(fill="x", pady=(0, 10), before=self.login_button)
        else:
            self.continue_button.pack_forget()

    def _remember_changed(self):
        try:
            options = loadUserOptions()
            options["remember_login"] = self.remember.get()
            saveUserOptions(options)
            if not self.remember.get():
                credential_store.forget_session()
                self._show_continue()
        except Exception as error:
            self.status.config(text=f"Could not save this preference: {error}")

    def restore(self):
        info = credential_store.saved_session_info()
        if (self.controller.closing or not info
                or self.login_button.instate(["disabled"])):
            return
        self.provider = info["provider"]
        agent_class = PROVIDERS[self.provider]
        self._set_busy(True)
        self.status.config(text=f"Signing in to {info.get('account') or PROVIDER_NAMES[self.provider]}...")
        self.controller.worker.submit(
            lambda report: self.controller.worker.register_resource(agent_class.restore()),
            self._logged_in, self._restore_failed,
        )

    def _restore_failed(self, error):
        self._set_busy(False)
        self._show_continue()
        if isinstance(error, credential_store.SavedLoginInvalid):
            self.status.config(text=f"{error}. Please log in again.")
        else:
            self.status.config(text=f"Could not sign in automatically: {error}")

    def _update_gmail_hint(self):
        configured = self.gmail_credentials_file or GmailAgent.client_path().exists()
        self.gmail_setup_button.config(
            text="Change Gmail client JSON..." if configured else "Choose Gmail client JSON...")
        self.gmail_hint.config(text="" if configured else
                               "Gmail needs a one-time setup: choose your Google OAuth client JSON.")

    def choose_gmail_client(self):
        if self.controller.closing or self.login_button.instate(["disabled"]):
            return
        filename = filedialog.askopenfilename(
            parent=self, title="Select Google Desktop app OAuth client JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*")],
        )
        if not filename:
            return
        try:
            saved = GmailAgent.save_client_file(filename)
        except Exception as error:
            self.status.config(text=f"That file cannot be used: {error}")
            return
        # Use the saved copy now (even over GMAIL_CLIENT_SECRET_FILE) and on later launches.
        self.gmail_credentials_file = str(saved)
        self._update_gmail_hint()
        self.status.config(text="Gmail client saved. Click Log in with Gmail.")

    def login(self):
        if self.controller.closing or self.login_button.instate(["disabled"]):
            return
        self._set_busy(True)
        self.provider = "microsoft"
        self.status.config(text="Connecting to Outlook...")
        remember = self.remember.get()
        self.controller.worker.submit(
            lambda report: self.controller.worker.register_resource(authenticate(remember=remember)),
            self._logged_in, self._login_failed,
        )

    def login_gmail(self):
        if self.controller.closing or self.login_button.instate(["disabled"]):
            return
        self.provider = "gmail"
        self._set_busy(True)
        self.status.config(text="Connecting to Gmail...")
        credentials_file = self.gmail_credentials_file
        remember = self.remember.get()
        self.controller.worker.submit(
            lambda report: self.controller.worker.register_resource(
                GmailAgent.authenticate(credentials_file, remember=remember)),
            self._logged_in, self._login_failed,
        )

    def _logged_in(self, client):
        if getattr(self.controller, "closing", False) is True:
            return
        try:
            options = loadUserOptions()
            if not client.mailbox_key or options.get("mailbox_key") != client.mailbox_key:
                options.pop("last_sift_at", None)
                options.pop("last_sift_ids", None)
            if self.provider == "microsoft" and options.get("microsoft_id_format") != "immutable":
                options.pop("last_sift_at", None)
                options.pop("last_sift_ids", None)
                options["microsoft_id_format"] = "immutable"
            options["mailbox_key"] = client.mailbox_key
            options["provider"] = self.provider
            saveUserOptions(options)
        except Exception as error:
            client.logout()
            self._login_failed(error)
            return
        self._set_busy(False)
        self.controller.email_agent = client
        self.controller.show_page("Main")

    def _login_failed(self, error):
        self._set_busy(False)
        self._show_continue()
        self.status.config(text=f"Login failed: {error}")
