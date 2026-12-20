import re

# Only these applications can be remembered as contextual targets.
APP_NAMES = {
    "notepad",
    "calculator",
    "paint",
    "file explorer",
    "explorer",
    "task manager",
    "settings",
}

_last_target = None


def remember_successful_open(command, response):
    """Remember an approved app only after its open handler confirms success."""
    global _last_target

    if not isinstance(command, str) or not isinstance(response, str):
        return False

    command = re.sub(r"\s+", " ", command.lower()).strip()
    response = response.strip().lower()

    match = re.fullmatch(r"(?:open|launch|start)\s+(.+)", command)
    if not match:
        return False

    target = match.group(1).strip()
    if target not in APP_NAMES:
        return False

    if response != f"opening {target}.":
        return False

    _last_target = target
    return True


def resolve_follow_up(user_input):
    """
    Return (resolved_command, clarification).
    Ordinary commands return (None, None).
    """
    global _last_target

    if not isinstance(user_input, str):
        return None, None

    command = re.sub(r"[^a-z0-9\s]", " ", user_input.lower())
    command = re.sub(r"\s+", " ", command).strip()

    open_phrases = {
        "open it",
        "open it again",
        "open that",
        "open that again",
        "reopen it",
        "reopen that",
        "launch it again",
        "start it again",
        "do the same",
    }

    close_phrases = {
        "close it",
        "close it please",
        "close that",
        "close that please",
    }

    if command not in open_phrases and command not in close_phrases:
        return None, None

    if not _last_target:
        return None, "I’m not sure which application you mean. Please tell me its name."

    if command in open_phrases:
        return f"open {_last_target}", None

    if _last_target == "settings":
        return f"close {_last_target}", None

    # Existing system control will request confirmation before closing.
    return f"close {_last_target}", None


def reset_context():
    """Used by tests and explicit context resets."""
    global _last_target
    _last_target = None
