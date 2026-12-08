"""Inline editor for an email rule."""

import copy
import tkinter as tk

import ttkbootstrap as ttk

from app.rules.definitions import (
    MATCH_DEFINITIONS,
    MATCH_TYPES_BY_LABEL,
    match_type_label,
)
from app.widgets.action_list_editor import ActionListEditor
from app.widgets.field_editor import FieldEditor
from app.rules.validation import validate_rule


class RuleEditor(ttk.Frame):
    def __init__(
        self,
        parent,
        rule,
        on_save,
        on_cancel,
        allow_match_type_changes=False,
        allow_action_type_changes=True,
        destinations=None,
    ):
        super().__init__(parent, padding=(10, 8))
        self.rule = copy.deepcopy(rule)
        self.on_save = on_save

        self.name = tk.StringVar(value=self.rule.get("name", ""))
        self.priority = tk.StringVar(value=str(self.rule.get("priority", 100)))
        self.match_type = tk.StringVar(value=self.rule.get("type", ""))
        self.match_type_display = tk.StringVar(
            value=match_type_label(self.match_type.get())
        )

        self._add_entry("Name", self.name, 0)
        self._build_match_selector(allow_match_type_changes)
        ttk.Label(self, text="Priority:").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=3)
        priority = ttk.Frame(self)
        priority.grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Entry(priority, textvariable=self.priority, width=8).pack(side="left")
        ttk.Label(priority, text="Lower numbers run first.",
                  bootstyle="secondary").pack(side="left", padx=(10, 0))

        ttk.Label(self, text="Conditions:").grid(
            row=3, column=0, sticky="nw", padx=(0, 10), pady=3
        )
        self.condition_container = ttk.Frame(self)
        self.condition_container.grid(row=3, column=1, sticky="ew", pady=3)
        self._build_condition_editor()

        ttk.Label(self, text="Actions:").grid(
            row=4, column=0, sticky="nw", padx=(0, 10), pady=3
        )
        self.action_editor = ActionListEditor(
            self,
            self.rule.get("modify", {}),
            allow_changes=allow_action_type_changes,
            destinations=destinations,
        )
        self.action_editor.grid(row=4, column=1, sticky="ew", pady=3)

        self.error = ttk.Label(self, text="", bootstyle="danger")
        self.error.grid(row=5, column=0, columnspan=2, sticky="w", pady=(5, 0))

        buttons = ttk.Frame(self)
        buttons.grid(row=6, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(
            buttons,
            text="Cancel",
            command=on_cancel,
            bootstyle="secondary outline",
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            buttons,
            text="Save",
            command=self.save,
            bootstyle="success",
        ).pack(side="left")

        self.grid_columnconfigure(1, weight=1)

    def _build_match_selector(self, allow_changes):
        ttk.Label(self, text="Match type:").grid(
            row=1, column=0, sticky="nw", padx=(0, 10), pady=3
        )
        if allow_changes:
            selector = ttk.Combobox(
                self,
                textvariable=self.match_type_display,
                values=tuple(MATCH_TYPES_BY_LABEL),
                state="readonly",
            )
            selector.grid(row=1, column=1, sticky="ew", pady=3)
            selector.bind("<<ComboboxSelected>>", self._change_match_type)
        else:
            ttk.Label(
                self,
                text=self.match_type_display.get() or "Not specified",
            ).grid(row=1, column=1, sticky="nw", pady=3)

    def _build_condition_editor(self):
        for child in self.condition_container.winfo_children():
            child.destroy()
        self.condition_editor = FieldEditor(
            self.condition_container,
            self.rule.get("settings", {}),
        )
        self.condition_editor.pack(fill="x")
        if self.rule.get("type") == "match_default":
            ttk.Label(self.condition_container, text="Applies to every message that matches no other rule.",
                      wraplength=400, bootstyle="warning").pack(anchor="w", pady=4)

    def _change_match_type(self, _event):
        match_type = MATCH_TYPES_BY_LABEL[self.match_type_display.get()]
        self.match_type.set(match_type)
        self.rule["type"] = match_type
        self.rule["settings"] = copy.deepcopy(MATCH_DEFINITIONS[match_type])
        self._build_condition_editor()

    def _add_entry(self, label, variable, row):
        ttk.Label(self, text=f"{label}:").grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=3
        )
        ttk.Entry(self, textvariable=variable).grid(
            row=row, column=1, sticky="ew", pady=3
        )

    def save(self):
        name = self.name.get().strip()
        if not name:
            self.error.config(text="A rule name is required.")
            return

        try:
            priority = int(self.priority.get())
            conditions = self.condition_editor.values()
            actions = self.action_editor.values()
        except ValueError:
            self.error.config(
                text="Priority and numeric settings must be numbers."
            )
            return

        if not actions:
            self.error.config(text="Add at least one action to the rule.")
            return

        self.rule["name"] = name
        self.rule["priority"] = priority
        self.rule["type"] = self.match_type.get()
        self.rule["settings"] = conditions
        self.rule["modify"] = actions

        try:
            validate_rule(self.rule)
            self.on_save(self.rule)
        except Exception as error:
            self.error.config(text=f"Could not save rule: {error}")
