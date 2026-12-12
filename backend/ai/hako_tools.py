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
    "inkscape": ("inkscape", "инкскейп"),
    "kdenlive": ("kdenlive",),
    "zotero": ("zotero",),
    "drawio": ("draw.io", "diagrams.net", "draw io"),
    "pytest": ("pytest", "py.test"),
}
_ALIASES_BY_NAME = {name: identifier for identifier, names in ALIASES.items() for name in names}


def resolve_tool(value: str) -> str | None:
    name = " ".join(normalize("NFKC", value).casefold().split())
    return name if name in ALIASES else _ALIASES_BY_NAME.get(name)


# Only public identity and use categories were checked. No price, quota, licence or
# service availability inferred from the catalogue. Runtime never follows these links.
_SOURCES = {
    "chatgpt": (
        "ChatGPT",
        "chat",
        "https://help.openai.com/en/articles/9260256-chatgpt-capabilities-overview",
    ),
    "codex": ("Codex", "coding", "https://github.com/openai/codex"),
    "claude": (
        "Claude",
        "chat",
        "https://support.claude.com/en/articles/8114491-get-started-with-claude",
    ),
    "claude-code": ("Claude Code", "coding", "https://code.claude.com/docs/en/overview"),
    "cursor": ("Cursor", "coding", "https://cursor.com/"),
    "opencode": ("OpenCode", "coding", "https://opencode.ai/docs/"),
    "github-copilot": (
        "GitHub Copilot",
        "coding",
        "https://docs.github.com/en/copilot/get-started/about-github-copilot",
    ),
    "gemini": ("Gemini", "chat", "https://support.google.com/gemini/answer/13278668?hl=en"),
    "gemini-cli": ("Gemini CLI", "coding", "https://github.com/google-gemini/gemini-cli"),
    "gigachat": ("GigaChat", "chat", "https://developers.sber.ru/docs/ru/gigachat/guides/main"),
    "inkscape": ("Inkscape", "design", "https://inkscape.org/about/"),
    "kdenlive": ("Kdenlive", "video", "https://kdenlive.org/"),
    "zotero": ("Zotero", "research", "https://www.zotero.org/"),
    "drawio": ("draw.io", "diagram", "https://www.drawio.com/"),
    "pytest": ("pytest", "testing", "https://docs.pytest.org/en/stable/"),
}
_CAPABILITIES = {
    "coding": "Подготовить изменение кода и предложить способ проверки.",
    "chat": "Разобрать постановку и составить план ручной проверки.",
    "design": "Подготовить векторную графику и проверить экспорт.",
    "video": "Смонтировать фрагмент и проверить воспроизведение.",
    "research": "Зафиксировать источники и проверить их применимость.",
    "diagram": "Сопоставить схему с согласованным контрактом.",
    "testing": "Проверить ожидаемое поведение кода Python на примерах.",
}


def catalogue() -> list[dict]:
    return [
        {
            "id": identifier,
            "name": name,
            "aliases": list(ALIASES[identifier]),
            "category": category,
            "capability": _CAPABILITIES[category],
            "limitation": "Проверьте доступ, правила проекта и допустимость материалов вручную.",
            "source": url,
            "checked_on": "2026-12-13",
            "trust": "identity_and_category",
            "free_access": "unknown",
            "paid_profile": "individual_if_declared"
            if category in {"chat", "coding"}
            else "unknown",
        }
        for identifier, (name, category, url) in sorted(_SOURCES.items())
    ]


def recommendations(tools: list[dict], activity: str, *, allow_ai: bool) -> dict:
    """Rank tools, never people. A paid plan doesn't establish quota or local access."""
    options = []
    for item in tools:
        if item["id"] not in _SOURCES or item["availability"] not in {"available", "limited"}:
            continue
        category = _SOURCES[item["id"]][1]
        if category != activity and not (activity == "testing" and category == "coding"):
            continue
        if category in {"coding", "chat"} and not allow_ai:
            continue
        options.append(
            {
                "id": item["id"],
                "availability": item["availability"],
                "access": item["access"],
                "instruction": _CAPABILITIES[category],
            }
        )
    options.sort(key=lambda t: (t["availability"] != "available", t["access"] != "free", t["id"]))
    return {
        "activity": activity,
        "options": options,
        "declared_free_option": any(t["access"] == "free" for t in options),
        "manual": "Сверьте вход и ожидаемый результат. Сделайте шаг и проверьте его по критерию.",
        "checks": ["licence", "watermark", "confidentiality", "event_rules", "shared_quota"],
    }
