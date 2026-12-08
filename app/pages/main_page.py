"""Main application page and its notebook tabs."""

import tkinter as tk
from tkinter import filedialog, messagebox
import json
from threading import Event

import ttkbootstrap as ttk
from azure.identity import AuthenticationRequiredError

from app.services.sifting import sift
from app.services.control import SiftCancelled
from app.parser.parser import (
    loadUserOptions,
    saveUserOptions,
)
from app.rules.definitions import create_rule_template, describe_action
from app.widgets.rule_card import RuleCard
from app.widgets.rule_editor import RuleEditor
from app.widgets.scrollable_frame import ScrollableFrame
from app.widgets.unsubscribe_tab import UnsubscribeTab


STATUS_LABELS = {"pending": "To do", "done": "Done", "uncertain": "Needs review"}


class _MirroredLabel:
    """Lets one status message appear on both the Sift and Results tabs."""

    def __init__(self, *labels):
        self.labels = labels

    def config(self, **options):
        for label in self.labels:
            label.config(**options)

    configure = config

    def cget(self, option):
        return self.labels[0].cget(option)


def error_text(error):
    cause = error
    while cause is not None:
        if isinstance(cause, AuthenticationRequiredError):
            return "Your Microsoft session needs a fresh login. Log out, then log in again"
        cause = cause.__cause__
    return str(error)


class MainPage(ttk.Frame):
    def __init__(self, parent, controller):
        super().__init__(parent)
        self.controller = controller
        self.sifting = False
        self.unsubscribing = False
        self.cancel_event = Event()
        self.preview_result = None
        self.destinations = {}
        self.latest_records = []
        self.result_rows = {}
        self.loading_destinations = False
        self.sift_mode = tk.StringVar(value="since_last")
        self.max_emails = tk.StringVar(value="100")
        self.dark_mode = tk.BooleanVar(value=self._saved_dark_mode())

        self.notebook = ttk.Notebook(self, bootstyle="primary")
        self.notebook.pack(fill="both", expand=True, padx=16, pady=16)

        self.sift_tab = ttk.Frame(self.notebook)
        self.rules_tab = ttk.Frame(self.notebook)
        self.settings_tab = ttk.Frame(self.notebook)
        self.results_tab = ttk.Frame(self.notebook)

        self.notebook.add(self.sift_tab, text="Sift")
        self.notebook.add(self.rules_tab, text="Rules")
        self.unsubscribe_tab = UnsubscribeTab(self.notebook, self)
        self.notebook.add(self.unsubscribe_tab, text="Unsubscribe")
        self.notebook.add(self.settings_tab, text="Settings")
        self.notebook.add(self.results_tab, text="Results")

        self._build_logout_button()
        self._build_sift_tab()
        self._build_rules_tab()
        self._build_settings_tab()
        self._build_results_tab()
        self.status = _MirroredLabel(self.status, self.results_status)

        self.refresh_rules()
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _build_logout_button(self):
        self.logout_button = ttk.Button(
            self,
            text="Log out",
            command=self.logout,
            bootstyle="danger outline",
            padding=(10, 2),
        )
        self.logout_button.place(relx=1.0, x=-26, y=19, anchor="ne")
        self.account_label = ttk.Label(self, text="", bootstyle="secondary")
        self.account_label.place(relx=1.0, x=-110, y=24, anchor="ne")

    def _build_sift_tab(self):
        ttk.Label(
            self.sift_tab,
            text="Sift your inbox",
            font=("Mouldy Cheese", 30),
            bootstyle="primary",
        ).pack(pady=(48, 8))

        ttk.Label(
            self.sift_tab,
            text="Choose which messages to process, then run your rules.",
            bootstyle="secondary",
        ).pack(pady=(0, 24))

        scope = ttk.LabelFrame(
            self.sift_tab,
            text="Emails to sift",
            padding=(12, 8),
        )
        scope.pack()
        ttk.Radiobutton(
            scope,
            text="Only emails received since the last successful sift",
            variable=self.sift_mode,
            value="since_last",
        ).pack(anchor="w")
        ttk.Radiobutton(
            scope,
            text="Newest emails again (up to the limit set in Settings)",
            variable=self.sift_mode,
            value="all",
        ).pack(anchor="w")

        self.last_sift_label = ttk.Label(self.sift_tab, text="")
        self.last_sift_label.pack(pady=(8, 0))
        self._refresh_sift_options()

        self.go_button = ttk.Button(
            self.sift_tab,
            text="Preview",
            command=self.attempt_go,
            bootstyle="success",
            padding=(34, 10),
        )
        self.go_button.pack(pady=(20, 8))
        self.cancel_button = ttk.Button(
            self.sift_tab, text="Cancel", command=self.cancel_sift,
            state="disabled", bootstyle="secondary outline",
        )
        self.cancel_button.pack(pady=(0, 8))
        self.progress = ttk.Progressbar(self.sift_tab, length=360)
        self.progress.pack(pady=(0, 8))

        self.status = ttk.Label(
            self.sift_tab,
            text="",
            justify="center",
            wraplength=540,
        )
        self.status.pack()

    def _build_rules_tab(self):
        heading = ttk.Frame(self.rules_tab)
        heading.pack(fill="x", padx=30, pady=(28, 14))

        ttk.Label(
            heading,
            text="Rules",
            font=("Mouldy Cheese", 30),
            bootstyle="primary",
        ).grid(row=0, column=0, sticky="w")

        ttk.Button(
            heading,
            text="Add rule",
            command=self.show_new_rule_editor,
            bootstyle="primary",
        ).grid(row=0, column=2, sticky="e", padx=(8, 0))
        self.destinations_button = ttk.Button(
            heading, text="Refresh folders / labels", command=self.refresh_destinations,
            bootstyle="secondary outline",
        )
        self.destinations_button.grid(row=0, column=1, sticky="e")
        ttk.Label(heading, text="Each email is checked against your rules, lowest priority number first.",
                  bootstyle="secondary").grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

        heading.grid_columnconfigure(1, weight=1)

        rules_box = ttk.LabelFrame(
            self.rules_tab,
            text="Configured rules",
            padding=8,
        )
        rules_box.pack(fill="both", expand=True, padx=30, pady=(0, 30))

        self.rules_list = ScrollableFrame(rules_box)
        self.rules_list.pack(fill="both", expand=True)

    def _build_settings_tab(self):
        ttk.Label(
            self.settings_tab,
            text="Settings",
            font=("Mouldy Cheese", 30),
            bootstyle="primary",
        ).pack(pady=(40, 12))

        ttk.Label(
            self.settings_tab,
            text="Personalize how the application looks and behaves.",
            bootstyle="secondary",
        ).pack(pady=(0, 24))

        sifting = ttk.LabelFrame(self.settings_tab, text="Sifting", padding=20)
        sifting.pack(fill="x", padx=80, pady=(0, 16))
        ttk.Label(sifting, text="Emails per sift",
                  font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(sifting, text="The most emails one Preview looks at (1 to 10000).",
                  bootstyle="secondary").grid(row=1, column=0, sticky="w", pady=(3, 0))
        limit = ttk.Frame(sifting)
        limit.grid(row=0, column=1, rowspan=2, sticky="e", padx=(20, 0))
        ttk.Entry(limit, textvariable=self.max_emails, width=8).pack(side="left")
        ttk.Button(limit, text="Save", command=self.save_max_emails,
                   bootstyle="secondary outline").pack(side="left", padx=(8, 0))
        self.max_emails_status = ttk.Label(sifting, text="")
        self.max_emails_status.grid(row=2, column=0, columnspan=2, sticky="e", pady=(4, 0))
        sifting.grid_columnconfigure(0, weight=1)

        appearance = ttk.LabelFrame(
            self.settings_tab,
            text="Appearance",
            padding=20,
        )
        appearance.pack(fill="x", padx=80)

        ttk.Label(
            appearance,
            text="Dark mode",
            font=("TkDefaultFont", 11, "bold"),
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            appearance,
            text="Use a darker color palette throughout the application.",
            bootstyle="secondary",
        ).grid(row=1, column=0, sticky="w", pady=(3, 0))

        ttk.Checkbutton(
            appearance,
            variable=self.dark_mode,
            command=self.toggle_dark_mode,
            bootstyle="success round toggle",
        ).grid(row=0, column=1, rowspan=2, sticky="e", padx=(20, 0))

        appearance.grid_columnconfigure(0, weight=1)

    @staticmethod
    def _saved_dark_mode():
        try:
            return bool(loadUserOptions().get("dark_mode", False))
        except Exception:
            return False

    def toggle_dark_mode(self):
        enabled = bool(self.dark_mode.get())
        options = loadUserOptions()
        options["dark_mode"] = enabled
        saveUserOptions(options)

        theme = "darkly" if enabled else "flatly"
        self.controller.style.theme_use(theme)
        self.rules_list.sync_theme()

    def _on_tab_changed(self, _event):
        selected_tab = self.notebook.tab(self.notebook.select(), "text")
        if selected_tab == "Rules":
            self.refresh_rules()

    def refresh_rules(self):
        self.rules_list.clear()

        try:
            options = loadUserOptions()
            rules = options.get("rules", [])
            self.max_emails.set(str(options.get("max_emails", 100)))
        except Exception as error:
            ttk.Label(
                self.rules_list.content,
                text=f"Failed to load rules: {error}",
            ).pack(padx=10, pady=10)
            return

        indexed_rules = sorted(
            enumerate(rules),
            key=lambda item: item[1].get("priority", 100),
        )

        if not indexed_rules:
            ttk.Label(
                self.rules_list.content,
                text="No rules have been configured yet.",
            ).pack(padx=10, pady=20)
            return

        for rule_index, rule in indexed_rules:
            RuleCard(
                self.rules_list.content,
                rule,
                destinations=self.destinations,
                on_save=lambda updated_rule, index=rule_index: self.save_rule(
                    index, updated_rule
                ),
                on_delete=lambda index=rule_index: self.delete_rule(index),
            ).pack(
                fill="x",
                padx=4,
                pady=4,
            )

    def save_max_emails(self):
        try:
            max_emails = int(self.max_emails.get())
            if not 1 <= max_emails <= 10000:
                raise ValueError
        except ValueError:
            self.max_emails_status.config(
                text="Enter a whole number from 1 to 10000.",
                foreground="red",
            )
            return

        options = loadUserOptions()
        options["max_emails"] = max_emails
        saveUserOptions(options)
        self.max_emails.set(str(max_emails))
        self.max_emails_status.config(text="Saved", foreground="green")

    def show_new_rule_editor(self):
        self.rules_list.clear()

        editor_box = ttk.LabelFrame(
            self.rules_list.content,
            text="New rule",
            padding=6,
            bootstyle="primary",
        )
        editor_box.pack(fill="x", padx=4, pady=4)

        RuleEditor(
            editor_box,
            create_rule_template(),
            on_save=self.add_rule,
            on_cancel=self.refresh_rules,
            allow_match_type_changes=True,
            allow_action_type_changes=True,
            destinations=self.destinations,
        ).pack(fill="x")

    def add_rule(self, new_rule):
        options = loadUserOptions()
        options.setdefault("rules", []).append(new_rule)
        saveUserOptions(options)
        self.refresh_rules()

    def save_rule(self, rule_index, updated_rule):
        options = loadUserOptions()
        rules = options.setdefault("rules", [])

        if rule_index >= len(rules):
            raise IndexError("The rule no longer exists.")

        rules[rule_index] = updated_rule
        saveUserOptions(options)
        self.refresh_rules()

    def delete_rule(self, rule_index):
        options = loadUserOptions()
        rules = options.setdefault("rules", [])

        if rule_index >= len(rules):
            raise IndexError("The rule no longer exists.")

        rules.pop(rule_index)
        saveUserOptions(options)
        self.refresh_rules()

    def on_show(self):
        account = getattr(self.controller.email_agent, "account", None)
        self.account_label.config(text=f"Signed in as {account}" if isinstance(account, str) and account else "")
        self.preview_result = None
        self.apply_button.config(state="disabled")
        self.latest_records = []
        self._show_records([])
        self._refresh_sift_options()
        self.status.config(text="Ready to sift.")
        self.unsubscribe_tab.reset()
        self.refresh_destinations()

    def refresh_destinations(self):
        if self.sifting or self.loading_destinations or self.controller.closing:
            return
        self.loading_destinations = True
        self.destinations_button.config(state="disabled")
        self.controller.worker.submit(
            lambda report: self.controller.email_agent.list_destinations(),
            self._destinations_loaded, self._destinations_failed,
        )

    def _destinations_loaded(self, destinations):
        self.loading_destinations = False
        self.destinations = destinations
        self.destinations_button.config(state="normal")
        self.refresh_rules()

    def _destinations_failed(self, error):
        self.loading_destinations = False
        self.destinations_button.config(state="normal")
        self.status.config(text=f"Could not load folders / labels: {error_text(error)}.")

    def _build_results_tab(self):
        top = ttk.Frame(self.results_tab)
        top.pack(fill="x", padx=20, pady=(12, 8))
        top.grid_columnconfigure(0, weight=1)
        ttk.Label(top, text="Preview shows what each rule will do. Nothing changes until you apply it.",
                  bootstyle="secondary").grid(row=0, column=0, sticky="w")
        self.results_status = ttk.Label(top, text="", wraplength=560, justify="left")
        self.results_status.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.apply_button = ttk.Button(
            top, text="Apply these changes", command=self.apply_preview,
            state="disabled", bootstyle="warning", padding=(16, 6),
        )
        self.apply_button.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        box = ttk.Frame(self.results_tab)
        box.pack(fill="both", expand=True, padx=20)
        columns = (("subject", "Subject", 190), ("sender", "From", 150), ("rule", "Rule", 110),
                   ("action", "Action", 150), ("status", "Status", 90), ("details", "Notes", 160))
        self.results = ttk.Treeview(box, columns=[name for name, _, _ in columns], show="headings")
        for column, heading, width in columns:
            self.results.heading(column, text=heading)
            self.results.column(column, width=width, minwidth=60)
        vertical = ttk.Scrollbar(box, orient="vertical", command=self.results.yview)
        horizontal = ttk.Scrollbar(box, orient="horizontal", command=self.results.xview)
        self.results.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.results.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        box.grid_rowconfigure(0, weight=1)
        box.grid_columnconfigure(0, weight=1)
        self.results_empty = ttk.Label(box, text="Run Preview on the Sift tab to see what your rules will do.",
                                       bootstyle="secondary")
        buttons = ttk.Frame(self.results_tab)
        buttons.pack(fill="x", padx=20, pady=12)
        ttk.Button(buttons, text="Export report", command=self.export_report,
                   bootstyle="secondary outline").pack(side="left")
        ttk.Label(buttons, text="Interrupted run? Select a 'Needs review' row:",
                  bootstyle="secondary").pack(side="left", padx=(16, 6))
        ttk.Button(buttons, text="Retry it", command=lambda: self.resolve_action(False),
                   bootstyle="secondary outline").pack(side="left")
        ttk.Button(buttons, text="Mark it done", command=lambda: self.resolve_action(True),
                   bootstyle="secondary outline").pack(side="left", padx=(6, 0))

    def _show_records(self, records):
        self.latest_records = records
        self.result_rows = {}
        self.results.delete(*self.results.get_children())
        for row in records:
            for index, step in enumerate(row["actions"]):
                item = self.results.insert("", "end", values=(
                    row["subject"], row.get("sender", ""), step["rule"],
                    describe_action(step["action"], step["settings"], self.destinations),
                    STATUS_LABELS.get(step["status"], step["status"]), step.get("error") or ""))
                self.result_rows[item] = (row["message_id"], index, step["status"])
        if self.result_rows:
            self.results_empty.place_forget()
        else:
            self.results_empty.place(relx=0.5, rely=0.4, anchor="center")

    def resolve_action(self, completed):
        if self.sifting or not self.preview_result or not self.preview_result.journal:
            return
        selected = self.results.selection()
        allowed = {"pending", "uncertain"} if completed else {"uncertain"}
        if not selected or self.result_rows[selected[0]][2] not in allowed:
            messagebox.showinfo("Select an action", "Preview the interrupted batch, then select an action that needs review.", parent=self)
            return
        message_id, index, _ = self.result_rows[selected[0]]
        if not messagebox.askyesno("Review mailbox first", "Check this message in your mailbox first.\n\n" + (
            "Marking this action completed will skip it on resume. Continue?" if completed else
            "Retrying may repeat a change the server already applied. Continue?"), parent=self):
            return
        try:
            self.preview_result.journal.resolve(message_id, index, completed, batch_id=self.preview_result.batch["batch_id"])
        except Exception as error:
            self.status.config(text=f"Could not update recovery record: {error}")
            return
        self.attempt_go()

    def export_report(self):
        filename = filedialog.asksaveasfilename(parent=self, defaultextension=".json", filetypes=[("JSON", "*.json")])
        if filename:
            try:
                from app.services.journal import write_private_json
                write_private_json(filename, {"messages": self.latest_records})
            except Exception as error:
                messagebox.showerror("Export failed", str(error), parent=self)

    def _refresh_sift_options(self):
        try:
            options = loadUserOptions()
        except Exception:
            return

        saved_mode = options.get("sift_mode", "since_last")
        if saved_mode in {"since_last", "all"}:
            self.sift_mode.set(saved_mode)

        last_sift_at = options.get("last_sift_at")
        if last_sift_at:
            display_time = last_sift_at.replace("T", " ").removesuffix("Z")
            self.last_sift_label.config(text=f"Sift checkpoint: {display_time} UTC")
        else:
            self.last_sift_label.config(text="No previous successful sift recorded")

    def _set_busy(self, busy):
        self.sifting = busy
        self.go_button.config(state="disabled" if busy else "normal")
        self.logout_button.config(state="disabled" if busy or getattr(self, "unsubscribing", False) is True else "normal")
        self.cancel_button.config(state="normal" if busy else "disabled")
        if hasattr(self, "apply_button"):
            self.apply_button.config(state="disabled")
        if not busy:
            self.progress.stop()

    def apply_preview(self):
        if self.preview_result is not None:
            self.attempt_go(preview=False)

    def attempt_go(self, preview=True):
        if self.sifting or self.controller.closing:
            return
        try:
            options = loadUserOptions()
        except Exception as error:
            self.status.config(text=f"Could not load rules: {error}")
            return
        mode = self.sift_mode.get()
        prepared = self.preview_result.batch if not preview and self.preview_result else None
        if not preview and prepared is None:
            return
        if preview:
            self.preview_result = None
        client = self.controller.email_agent
        self.cancel_event = Event()
        cancel = self.cancel_event
        self._set_busy(True)
        self.progress.config(mode="indeterminate", maximum=100, value=0)
        self.progress.start()
        self.status.config(text="Refreshing inbox...")
        self.controller.worker.submit(
            lambda report: sift(client, options, mode, cancel, report, preview=preview, prepared=prepared),
            self._sift_finished, self._sift_failed, self._sift_progress,
        )

    def cancel_sift(self):
        if self.sifting:
            self.cancel_event.set()
            self.cancel_button.config(state="disabled")
            self.status.config(text="Stopping after the current message/request finishes...")

    def _sift_progress(self, text, done, total):
        if total:
            self.progress.stop()
            self.progress.config(mode="determinate", maximum=total, value=done)
        if not self.cancel_event.is_set():
            self.status.config(text=f"{text} {done}/{total}" if total else text)

    def _sift_finished(self, result):
        self._set_busy(False)
        if hasattr(self, "_show_records"):
            self._show_records(result.records)
        if result.preview:
            self.preview_result = result
            uncertain = any(step["status"] == "uncertain" for row in result.records for step in row["actions"])
            count = sum(len(row["actions"]) for row in result.records)
            self.apply_button.config(state="disabled" if uncertain or result.warnings else "normal")
            plural = lambda number, word: f"{number} {word}{'' if number == 1 else 's'}"
            self.status.config(text=f"Preview: {plural(result.examined, 'email')}, {plural(count, 'action')}. " + (
                " ".join(result.warnings) if result.warnings else
                "Review the rows marked 'Needs review' before resuming." if uncertain else
                "Check the list, then choose Apply these changes." if count else
                "No rules matched. Apply to record these emails as sifted."))
            self.progress.stop()
            self.progress.config(mode="determinate", maximum=100, value=100)
            self.notebook.select(self.results_tab)
            return
        self.preview_result = None
        # Explicitly finish even when the inbox was empty and no per-message
        # progress events were emitted. Set this after stopping animation.
        self.progress.config(mode="determinate", maximum=100, value=100)
        try:
            # Merge into current settings so edits made during a run survive.
            if result.journal:
                result.journal.commit(result.batch["batch_id"])
            else:
                options = loadUserOptions()
                options.update(result.settings_update)
                saveUserOptions(options)
        except Exception as error:
            self.status.config(text=f"Emails processed, but checkpoint could not be saved: {error}")
            return
        self.status.config(text=(
            f"Examined {result.examined} emails; modified {result.modified} emails "
            f"with {result.modifications} actions."
        ))
        self._refresh_sift_options()

    def _sift_failed(self, error):
        self._set_busy(False)
        if hasattr(error, "records"):
            self._show_records(error.records)
        detail = "Sift cancelled." if isinstance(error, SiftCancelled) else f"Sift failed: {error_text(error)}."
        self.status.config(text=f"{detail} Completed changes remain; checkpoint was not advanced. Preview again to recover.")

    def logout(self):
        if self.sifting or getattr(self, "unsubscribing", False) is True or self.controller.closing:
            return
        client = self.controller.email_agent
        self._set_busy(True)
        self.cancel_button.config(state="disabled")
        self.status.config(text="Signing out...")

        async def disconnect(report):
            client.logout()
            await client.close()

        self.controller.worker.submit(disconnect, self._logged_out, self._logout_failed)

    def _logged_out(self, _result):
        self._set_busy(False)
        self.controller.email_agent = None
        self.destinations = {}
        self.preview_result = None
        self.status.config(text="")
        if not self.controller.closing:
            self.controller.show_page("Login")

    def _logout_failed(self, error):
        self._set_busy(False)
        self.status.config(text=f"Sign out failed: {error}. Try again.")
