"""Names and aliases from the approved Hako tool catalogue."""

from unicodedata import normalize

ALIASES = {
    "chatgpt": ("chatgpt", "chat gpt", "чатгпт", "чат джипити"),
    "codex": ("codex", "кодекс"),
    "claude": ("claude", "клод"),
    "claude-code": ("claude code", "клод код"),
    "cursor": ("cursor", "курсор"),
    "opencode": ("opencode", "open code", "опенкод"),
    "github-copilot": ("github copilot",),
    "gemini": ("gemini",),
    "gemini-cli": ("gemini cli",),
    "gigachat": ("gigachat", "giga chat", "гигачат"),
}
_ALIASES_BY_NAME = {name: identifier for identifier, names in ALIASES.items() for name in names}


def resolve_tool(value: str) -> str | None:
    name = " ".join(normalize("NFKC", value).casefold().split())
    return name if name in ALIASES else _ALIASES_BY_NAME.get(name)
