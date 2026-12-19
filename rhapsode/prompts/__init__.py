"""Versioned prompt templates.

Prompts live here as files, never as inline strings, and every generated quest
records the version that produced it (§7). Placeholders are `{{name}}` — not
`str.format`, because these templates contain JSON braces.
"""

import pathlib
import re

HERE = pathlib.Path(__file__).parent
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def load(version: str, **values: object) -> str:
    """Render `prompts/<version>.md` with `{{name}}` substituted from `values`.

    Raises if the template asks for something the caller did not supply — a
    silently empty `{{voice}}` is a prompt regression nobody notices until the
    dialogue goes flat.
    """
    path = HERE / f"{version}.md"
    if not path.exists():
        raise FileNotFoundError(f"no prompt template {version!r} in {HERE}")
    text = path.read_text()

    missing = {m.group(1) for m in _PLACEHOLDER.finditer(text)} - set(values)
    if missing:
        raise KeyError(f"prompt {version!r} needs {sorted(missing)}")

    return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), text).strip()
