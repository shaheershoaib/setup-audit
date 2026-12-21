"""Read a CLAUDE.md and its native @file imports for static audits.

Only imports extend this reader's instruction closure; Markdown links and named
reference paths do not. This audits the always-loaded control files, not model
behavior or conditional reference routing, and is not a Claude runtime loader.
"""
import re
from dataclasses import dataclass
from pathlib import Path


class InstructionError(ValueError):
    pass


@dataclass
class Instructions:
    files: dict

    @property
    def text(self):
        return "\n\n".join(self.files.values())


def imports(text):
    """Unquoted @paths outside Markdown code; support backslash spaces."""
    fence = None
    visible = []
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            visible.append("\n")
            continue
        visible.append("\n" if fence else line)

    # Code spans may cross a line break. Match complete backtick runs, and
    # keep paragraph/fence boundaries from joining unrelated spans.
    text = re.sub(r"(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)*?(?<!`)\1(?!`)",
                  lambda match: re.sub(r"[^\n]", " ", match.group()),
                  "".join(visible), flags=re.DOTALL)
    for line in text.splitlines():
        for match in re.finditer(r'''(?<![\w/"'])@((?:\\ |[^\s`<>"'()\[\]{}])+)''', line):
            yield match.group(1).rstrip(",;:").replace("\\ ", " ")


def load_instructions(path, max_depth=4):
    """Resolve relative imports from their containing file; fail on broken wiring."""
    files = {}

    def visit(candidate, stack):
        candidate = Path(candidate).expanduser().resolve()
        if candidate in stack:
            raise InstructionError("import cycle: " + " -> ".join(map(str, (*stack, candidate))))
        if len(stack) > max_depth:
            raise InstructionError(f"import depth exceeds {max_depth}: {candidate}")
        if candidate in files:
            return
        try:
            body = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise InstructionError(f"cannot read instruction {candidate}: {exc}") from exc
        files[candidate] = body
        for imported in imports(body):
            target = Path(imported).expanduser()
            if not target.is_absolute():
                target = candidate.parent / target
            visit(target, (*stack, candidate))

    visit(path, ())
    return Instructions(files)
