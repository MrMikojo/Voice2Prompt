"""The adaptive user dictionary: spoken shorthand -> what you actually mean."""
import json
import os
import re
import threading

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DICT_PATH = os.path.join(APP_DIR, "user_dictionary.json")
_lock = threading.Lock()

# "When I say X, I mean Y" (spoken during a call) teaches a new rule.
TEACH_RE = re.compile(r"\bwhen i say\s+[\"']?(.+?)[\"']?\s*,?\s+i mean\s+(.+?)[.!]?$", re.I)


def load() -> dict:
    with _lock:
        try:
            with open(DICT_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
    data.setdefault("mappings", {})
    return data


def save(data: dict) -> None:
    with _lock:
        with open(DICT_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


def add_rule(spoken: str, intended: str) -> None:
    data = load()
    data["mappings"][spoken.strip()] = intended.strip()
    save(data)


def remove_rule(spoken: str) -> None:
    data = load()
    data["mappings"].pop(spoken, None)
    save(data)


def apply(text: str, mappings: dict | None = None) -> str:
    """Replace known shorthand in a transcript (case-insensitive, whole phrases)."""
    mappings = load()["mappings"] if mappings is None else mappings
    for spoken, intended in sorted(mappings.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"\b{re.escape(spoken)}\b", lambda _m: intended, text, flags=re.I)
    return text


def parse_teaching(text: str) -> tuple[str, str] | None:
    m = TEACH_RE.search(text.strip())
    if not m:
        return None
    return m.group(1).strip(), m.group(2).strip()
