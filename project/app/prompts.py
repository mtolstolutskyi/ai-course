import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "prompts"
PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")


class TemplateError(Exception):
    pass


@dataclass(frozen=True)
class Template:
    name: str
    version: str
    temperature: float
    max_tokens: int
    schema: str
    system: str
    user: str

    @property
    def digest(self) -> str:
        return hashlib.sha256((self.system + self.user).encode("utf-8")).hexdigest()[:10]

    def fields(self) -> set[str]:
        return set(PLACEHOLDER.findall(self.system + self.user))

    def render(self, **values: str) -> list[dict]:
        missing = self.fields() - values.keys()
        if missing:
            raise TemplateError(f"не передано значень: {', '.join(sorted(missing))}")

        def fill(text: str) -> str:
            return PLACEHOLDER.sub(lambda m: escape(str(values[m.group(1)])), text)

        return [{"role": "system", "content": fill(self.system)}, {"role": "user", "content": fill(self.user)}]


def escape(value: str) -> str:
    return value.replace("<<<", "‹‹‹").replace(">>>", "›››").replace("{{", "{ {").replace("}}", "} }")


@lru_cache(maxsize=8)
def load(name: str, version: str) -> Template:
    path = ROOT / name / f"{version}.md"
    raw = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.S)
    if not match:
        raise TemplateError(f"{path.name}: немає заголовка ---")
    header = dict(line.split(": ", 1) for line in match.group(1).splitlines() if ": " in line)
    body = match.group(2)
    if "=== user ===" not in body:
        raise TemplateError(f"{path.name}: немає розділу === user ===")
    system, user = body.split("=== user ===", 1)
    return Template(name=name, version=header["version"], temperature=float(header["temperature"]),
                    max_tokens=int(header["max_tokens"]), schema=header["schema"], system=system.strip(),
                    user=user.strip())


def versions(name: str) -> list[str]:
    return sorted(p.stem for p in (ROOT / name).glob("v*.md"))
