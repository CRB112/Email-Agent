"""Saved rule summary card."""

from tkinter import messagebox

import ttkbootstrap as ttk

from app.rules.definitions import describe_actions, describe_match
from app.widgets.rule_editor import RuleEditor


class RuleCard(ttk.Frame):
    """A saved rule shown as a plain-English summary with Edit/Delete."""

    def __init__(self, parent, rule, on_save=None, on_delete=None, destinations=None):
        super().__init__(parent, padding=(12, 8), borderwidth=1, relief="solid")
        self.rule = rule
        self.on_save = on_save
        self.on_delete = on_delete
        self.destinations = destinations
        self.editor = None

        summary = ttk.Frame(self)
        summary.pack(fill="x")
        summary.grid_columnconfigure(0, weight=1)

        title = ttk.Frame(summary)
        title.grid(row=0, column=0, sticky="w")
        ttk.Label(title, text=rule.get("name", "Unnamed rule"),
                  font=("TkDefaultFont", 11, "bold")).pack(side="left")
        ttk.Label(title, text=f"  ·  priority {rule.get('priority', 100)}",
                  bootstyle="secondary").pack(side="left")

        self.summary_label = ttk.Label(
            summary, text=self.summary_text(rule, destinations),
            justify="left", wraplength=520,
        )
        self.summary_label.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.summary_label.bind("<Configure>", lambda event: event.widget.configure(
            wraplength=max(120, event.width)))

        buttons = ttk.Frame(summary)
        buttons.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))
        if self.on_save is not None:
            ttk.Button(buttons, text="Edit", command=self.show_editor,
                       bootstyle="primary outline").pack(side="left")
        if self.on_delete is not None:
            ttk.Button(buttons, text="Delete", command=self.confirm_delete,
                       bootstyle="danger outline").pack(side="left", padx=(6, 0))

    @staticmethod
    def summary_text(rule, destinations=None):
        return (f"When: {describe_match(rule)}\n"
                f"Then: {describe_actions(rule.get('modify', {}), destinations)}")

    def show_editor(self):
        if self.editor is not None:
            return

        self.editor = RuleEditor(
            self,
            self.rule,
            on_save=self.on_save,
            on_cancel=self.hide_editor,
            allow_match_type_changes=True,
            allow_action_type_changes=True,
            destinations=self.destinations,
        )
        self.editor.pack(fill="x", pady=(8, 0))

    def hide_editor(self):
        if self.editor is not None:
            self.editor.destroy()
            self.editor = None

    def confirm_delete(self):
        rule_name = self.rule.get("name", "this rule")
        confirmed = messagebox.askyesno(
            "Delete rule",
            f'Delete "{rule_name}"?',
            parent=self,
        )
        if confirmed:
            self.on_delete()
