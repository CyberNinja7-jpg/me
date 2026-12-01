"""Per-language helpers and detection."""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class Language:
    name: str
    comment: str
    run: Optional[str]     # command template, {file} placeholder
    test: Optional[str]


LANGUAGES = {
    ".py": Language("python", "#", "python3 {file}", "python3 -m unittest discover"),
    ".js": Language("javascript", "//", "node {file}", "npm test"),
    ".mjs": Language("javascript", "//", "node {file}", "npm test"),
    ".ts": Language("typescript", "//", "npx ts-node {file}", "npm test"),
    ".go": Language("go", "//", "go run {file}", "go test ./..."),
    ".rs": Language("rust", "//", None, "cargo test"),
    ".java": Language("java", "//", None, None),
    ".c": Language("c", "//", None, None),
    ".cpp": Language("cpp", "//", None, None),
    ".rb": Language("ruby", "#", "ruby {file}", None),
    ".php": Language("php", "//", "php {file}", None),
    ".sh": Language("shell", "#", "bash {file}", None),
    ".html": Language("html", "<!--", None, None),
    ".css": Language("css", "/*", None, None),
    ".json": Language("json", "", None, None),
    ".md": Language("markdown", "", None, None),
    ".sql": Language("sql", "--", None, None),
}


class LanguageSupport:
    @staticmethod
    def for_path(path) -> Optional[Language]:
        return LANGUAGES.get(Path(str(path)).suffix.lower())

    @classmethod
    def detect(cls, path):
        lang = cls.for_path(path)
        return lang.name if lang else "text"

    @classmethod
    def is_code(cls, path):
        lang = cls.for_path(path)
        return bool(lang) and lang.name not in ("json", "markdown", "html", "css")

    @classmethod
    def run_command(cls, path):
        lang = cls.for_path(path)
        return lang.run.format(file=path) if lang and lang.run else None

    @classmethod
    def comment_prefix(cls, path):
        lang = cls.for_path(path)
        return lang.comment if lang else "#"
