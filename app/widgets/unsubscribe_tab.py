"""Unsubscribe tab: scan for mailing lists, prune the list, then unsubscribe."""

import tkinter as tk
import webbrowser
from threading import Event
from tkinter import messagebox

import ttkbootstrap as ttk

from app.parser.parser import loadUserOptions, saveUserOptions
from app.services.control import SiftCancelled
from app.services.unsubscribe import group_subscriptions, now_iso, unsubscribe

STATUS_TEXT = {"pending": "To unsubscribe", "done": "Unsubscribed",
               "manual": "Needs browser", "failed": "Failed"}


class UnsubscribeTab(ttk.Frame):
    def __init__(self, parent, page):
        super().__init__(parent)
        self.page = page
        self.busy = False
        self.cancel_event = Event()
        self.subscriptions = []
        self.rows = {}
        self.scan_size = tk.StringVar(value="500")

        ttk.Label(self, text="Unsubscribe from pesky emails",
                  font=("Mouldy Cheese", 24), bootstyle="primary").pack(pady=(20, 4))
        ttk.Label(self, wraplength=700, justify="center", bootstyle="secondary", text=(
            "Find mailing lists in your recent mail. Remove any senders you want to "
            "keep, then unsubscribe from everything left in the list.")).pack(pady=(0, 12))

        controls = ttk.Frame(self)
        controls.pack()
        ttk.Label(controls, text="Scan newest").pack(side="left")
        ttk.Spinbox(controls, from_=50, to=5000, increment=50, width=6,
                    textvariable=self.scan_size).pack(side="left", padx=6)
        ttk.Label(controls, text="emails").pack(side="left", padx=(0, 12))
        self.scan_button = ttk.Button(controls, text="Find mailing lists",
                                      command=self.scan, bootstyle="success")
        self.scan_button.pack(side="left")
        self.cancel_button = ttk.Button(controls, text="Cancel", command=self.cancel,
                                        state="disabled", bootstyle="secondary outline")
        self.cancel_button.pack(side="left", padx=8)

        self.progress = ttk.Progressbar(self, length=360)
        self.progress.pack(pady=(10, 4))
        self.status = ttk.Label(self, text="", wraplength=700, justify="center")
        self.status.pack(pady=(0, 8))

        box = ttk.Frame(self)
        box.pack(fill="both", expand=True, padx=20)
        columns = ("sender", "emails", "subject", "method", "status")
        self.tree = ttk.Treeview(box, columns=columns, show="headings", selectmode="extended")
        for column, title, width in (("sender", "Sender", 220), ("emails", "Emails", 60),
                                     ("subject", "Latest subject", 260), ("method", "Method", 90),
                                     ("status", "Status", 200)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width, minwidth=50,
                             anchor="center" if column == "emails" else "w")
        vertical = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vertical.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        box.grid_rowconfigure(0, weight=1)
        box.grid_columnconfigure(0, weight=1)

        buttons = ttk.Frame(self)
        buttons.pack(fill="x", padx=20, pady=12)
        self.keep_button = ttk.Button(buttons, text="Keep selected",
                                      command=self.keep_selected, bootstyle="info outline")
        self.keep_button.pack(side="left")
        self.open_button = ttk.Button(buttons, text="Open unsubscribe page",
                                      command=self.open_selected, bootstyle="secondary outline")
        self.open_button.pack(side="left", padx=8)
        self.forget_button = ttk.Button(buttons, text="Forget kept senders",
                                        command=self.forget_kept, bootstyle="secondary outline")
        self.forget_button.pack(side="left")
        self.unsubscribe_button = ttk.Button(buttons, text="Unsubscribe from listed",
                                             command=self.unsubscribe, bootstyle="danger",
                                             state="disabled")
        self.unsubscribe_button.pack(side="right")
        self._refresh_buttons()

    # ----- state helpers -------------------------------------------------
    def reset(self):
        """Clear results when the account changes."""
        self.subscriptions = []
        self._show()
        self.status.config(text="")

    def _pending(self):
        return [item for item in self.subscriptions if item.status == "pending"]

    def _refresh_buttons(self):
        pending = len(self._pending())
        self.unsubscribe_button.config(
            text=f"Unsubscribe from {pending} listed" if pending else "Unsubscribe from listed",
            state="normal" if pending and not self.busy else "disabled")
        state = "disabled" if self.busy else "normal"
        for button in (self.scan_button, self.keep_button, self.open_button, self.forget_button):
            button.config(state=state)
        self.cancel_button.config(state="normal" if self.busy else "disabled")

    def _set_busy(self, busy):
        self.busy = busy
        self.page.unsubscribing = busy
        self.page.logout_button.config(state="disabled" if busy or self.page.sifting else "normal")
        if busy:
            self.cancel_event = Event()
            self.progress.config(mode="indeterminate", maximum=100, value=0)
            self.progress.start()
        else:
            self.progress.stop()
        self._refresh_buttons()

    def _show(self):
        self.rows = {}
        self.tree.delete(*self.tree.get_children())
        for item in self.subscriptions:
            label = f"{item.name} <{item.sender}>" if item.name else item.sender
            status = item.detail if item.status != "pending" else (item.note or STATUS_TEXT["pending"])
            row = self.tree.insert("", "end", values=(
                label, item.count, item.latest_subject, item.method, status))
            self.rows[row] = item
        self._refresh_buttons()

    def _progress(self, text, done, total):
        if total:
            self.progress.stop()
            self.progress.config(mode="determinate", maximum=total, value=done)
        if not self.cancel_event.is_set():
            self.status.config(text=f"{text} {done}/{total}" if total else text)

    def _agent(self):
        agent = self.page.controller.email_agent
        if agent is None or not getattr(agent, "supports_unsubscribe", False):
            self.status.config(text="Unsubscribe is currently available for Gmail accounts only.")
            return None
        return agent

    def _load_options(self):
        try:
            return loadUserOptions()
        except Exception as error:
            self.status.config(text=f"Could not load settings: {error}")
            return None

    # ----- actions -------------------------------------------------------
    def scan(self):
        if self.busy or self.page.controller.closing:
            return
        agent = self._agent()
        options = self._load_options()
        if agent is None or options is None:
            return
        try:
            size = int(self.scan_size.get())
            if not 1 <= size <= 5000:
                raise ValueError
        except ValueError:
            self.status.config(text="Enter a number of emails between 1 and 5000.")
            return
        keep = options.get("unsubscribe_keep", [])
        history = options.get("unsubscribed", {})
        self._set_busy(True)
        self.status.config(text="Looking for mailing lists...")
        cancel = self.cancel_event

        async def work(report):
            messages = await agent.get_list_headers(size, cancel=cancel, progress=report)
            return group_subscriptions(messages, keep, history), len(messages)

        self.page.controller.worker.submit(work, self._scanned, self._failed, self._progress)

    def _scanned(self, result):
        self.subscriptions, examined = result
        self._set_busy(False)
        self._show()
        self.progress.config(mode="determinate", maximum=100, value=100)
        if self.subscriptions:
            self.status.config(text=(
                f"Found {len(self.subscriptions)} mailing lists in {examined} emails. "
                "Select any you want to keep and choose Keep selected, then unsubscribe."))
        else:
            self.status.config(text=f"No mailing lists found in {examined} emails.")

    def _failed(self, error):
        self._set_busy(False)
        self._show()
        if isinstance(error, SiftCancelled):
            self.status.config(text="Stopped. Anything already unsubscribed is marked in the list.")
        else:
            self.status.config(text=f"Failed: {error}")
        self._save_history()

    def cancel(self):
        if self.busy:
            self.cancel_event.set()
            self.cancel_button.config(state="disabled")
            self.status.config(text="Stopping after the current request finishes...")

    def keep_selected(self):
        selected = [self.rows[row] for row in self.tree.selection()
                    if self.rows[row].status == "pending"]
        if not selected:
            messagebox.showinfo("Select senders", "Select the senders you want to keep first.",
                                parent=self)
            return
        options = self._load_options()
        if options is None:
            return
        keep = set(options.get("unsubscribe_keep", []))
        keep.update(item.sender for item in selected)
        options["unsubscribe_keep"] = sorted(keep)
        try:
            saveUserOptions(options)
        except Exception as error:
            self.status.config(text=f"Could not save kept senders: {error}")
            return
        self.subscriptions = [item for item in self.subscriptions if item not in selected]
        self._show()
        self.status.config(text=f"Keeping {len(selected)} sender(s); they won't be listed again.")

    def forget_kept(self):
        options = self._load_options()
        if options is None or not options.get("unsubscribe_keep"):
            self.status.config(text="No kept senders to forget.")
            return
        count = len(options["unsubscribe_keep"])
        if not messagebox.askyesno("Forget kept senders",
                                   f"Show {count} kept sender(s) in future scans again?", parent=self):
            return
        options["unsubscribe_keep"] = []
        try:
            saveUserOptions(options)
        except Exception as error:
            self.status.config(text=f"Could not save settings: {error}")
            return
        self.status.config(text="Kept senders forgotten. Scan again to see them.")

    def open_selected(self):
        selected = [self.rows[row] for row in self.tree.selection() if self.rows[row].web_url]
        if not selected:
            messagebox.showinfo("Select a sender", "Select senders that have an unsubscribe page.",
                                parent=self)
            return
        for item in selected[:10]:
            webbrowser.open(item.web_url)

    def unsubscribe(self):
        if self.busy or self.page.controller.closing:
            return
        pending = self._pending()
        agent = self._agent()
        if not pending or agent is None:
            return
        emails = sum(1 for item in pending if not item.one_click_url and item.mailto)
        manual = sum(1 for item in pending if item.method == "Web page")
        text = f"Unsubscribe from {len(pending)} sender(s)?"
        if emails:
            text += f"\n\n{emails} will be done by sending an unsubscribe email from your account."
        if manual:
            text += f"\n\n{manual} only offer a web page; you'll be asked to open those afterwards."
        if not messagebox.askyesno("Unsubscribe", text, parent=self):
            return
        self._set_busy(True)
        self.status.config(text="Unsubscribing...")
        self.page.controller.worker.submit(
            lambda report: unsubscribe(agent, pending, self.cancel_event, report),
            self._unsubscribed, self._failed, self._progress)

    def _unsubscribed(self, items):
        self._set_busy(False)
        self._show()
        self.progress.config(mode="determinate", maximum=100, value=100)
        self._save_history()
        done = sum(item.status == "done" for item in items)
        manual = [item for item in items if item.status == "manual"]
        failed = sum(item.status == "failed" for item in items)
        self.status.config(text=f"Unsubscribed from {done}. {len(manual)} need a browser, {failed} failed. "
                                "Senders can take a few days to stop emailing.")
        if manual and messagebox.askyesno(
                "Finish in browser",
                f"{len(manual)} sender(s) need you to confirm on their website.\n\n"
                f"Open {'the first 10' if len(manual) > 10 else 'them'} in your browser now?",
                parent=self):
            for item in manual[:10]:
                webbrowser.open(item.web_url)

    def _save_history(self):
        done = [item.sender for item in self.subscriptions if item.status == "done"]
        if not done:
            return
        options = self._load_options()
        if options is None:
            return
        history = dict(options.get("unsubscribed", {}))
        stamp = now_iso()
        history.update({sender: stamp for sender in done})
        options["unsubscribed"] = history
        try:
            saveUserOptions(options)
        except Exception as error:
            self.status.config(text=f"Unsubscribed, but history could not be saved: {error}")
