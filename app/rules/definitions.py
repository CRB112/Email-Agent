"""Editable defaults for every matcher and action supported by the parser."""

import copy


MATCH_DEFINITIONS = {
    "match_default": {},
    "match_subject": {"Sub": ""},
    "match_sender": {"Sender": ""},
    "match_domain": {"Domain": ""},
    "match_body_contains": {
        "Words": [],
        "Type": "Any",
        "CaseSensitive": False,
    },
    "match_subject_contains": {
        "Words": [],
        "Type": "Any",
        "CaseSensitive": False,
    },
    "match_sender_contains": {
        "Words": [],
        "Type": "Any",
        "CaseSensitive": False,
    },
    "match_domain_contains": {
        "Words": [],
        "Type": "Any",
        "CaseSensitive": False,
    },
}


def match_type_label(match_type):
    if match_type == "match_body":
        match_type = "match_body_contains"
    return match_type.removeprefix("match_").replace("_", " ").title()


MATCH_TYPES_BY_LABEL = {
    match_type_label(match_type): match_type
    for match_type in MATCH_DEFINITIONS
}


ACTION_DEFINITIONS = {
    "Delete": {},
    "Move": {"Folder": ""},
    "Mark": {"Mark_type": "Read", "Mark_op": "Read"},
}


FIELD_CHOICES = {
    "Type": ("Any", "All"),
}


def create_rule_template():
    match_type = "match_subject_contains"
    return {
        "name": "New rule",
        "type": match_type,
        "settings": copy.deepcopy(MATCH_DEFINITIONS[match_type]),
        "modify": {},
        "priority": 100,
    }


MATCH_SUBJECTS = {
    "subject": "Subject", "sender": "Sender", "domain": "Sender domain", "body": "Body",
}


def describe_match(rule):
    """One line of plain English for a rule's match, e.g. 'Subject contains any of: a, b'."""
    match_type = rule.get("type") or ""
    settings = rule.get("settings") or {}
    if match_type == "match_default":
        return "Every email no other rule matched"
    if match_type == "match_body":
        match_type = "match_body_contains"
    field = MATCH_SUBJECTS.get(match_type.removeprefix("match_").removesuffix("_contains"), "Email")
    if match_type.endswith("_contains"):
        words = [str(word) for word in settings.get("Words") or []]
        if not words:
            return f"{field} contains (no words set)"
        joined = ", ".join(f'"{word}"' for word in words)
        if len(words) == 1:
            text = f"{field} contains {joined}"
        else:
            text = f"{field} contains {'all' if settings.get('Type') == 'All' else 'any'} of {joined}"
        return text + (" (case-sensitive)" if settings.get("CaseSensitive") else "")
    value = next(iter(settings.values()), "") if settings else ""
    return f'{field} is "{value}"' if value else f"{field} (not set)"


def describe_action(action, settings, destinations=None):
    """Plain English for one action, e.g. 'Mark as read' or 'Move to Receipts'."""
    settings = settings or {}
    if action == "Delete":
        return "Delete"
    if action == "Move":
        folder = settings.get("Folder", "")
        names = {identifier: name for name, identifier in (destinations or {}).items()}
        folder = names.get(folder, folder)
        return f"Move to {folder}" if folder else "Move (no folder set)"
    if action == "Mark":
        kind = settings.get("Mark_type", "Read")
        operation = settings.get("Mark_op", "Read" if kind == "Read" else "Normal")
        if kind == "Read":
            return f"Mark as {operation.lower()}"
        return f"Set importance to {operation.lower()}"
    return str(action)


def describe_actions(actions, destinations=None):
    if not actions:
        return "No actions"
    order = [name for name in ("Mark", "Move", "Delete") if name in actions]
    order += [name for name in actions if name not in order]
    return ", then ".join(describe_action(name, actions[name], destinations) for name in order)
