"""The part of YAML (1.2) that settings files use: nested maps and lists, [a, b] and {a: 1}, quoted and plain text, numbers,
true/false and comments. Anything else is refused rather than misread. (Python has no YAML reader of its own.)"""

from __future__ import annotations

import json
import re

KEY = re.compile(r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s\[\]{}"',&*!|>%@`#][^\[\]{}"#]*?)\s*:(?:\s+(.*))?$""")


def loads(text: str):
    return _Reader(text).read()


class _Reader:
    def __init__(self, text: str):
        self.lines: list[tuple[int, int, str]] = []      # (line number, indent, text)
        self.i = 0
        for n, raw in enumerate(text.splitlines(), 1):
            line = _uncomment(raw).rstrip()
            if not line.strip():
                continue
            if line in ("---", "...") or line.startswith("%"):
                if self.lines and line == "---":
                    self._fail("there is a second document in the file", n)
                continue
            indent = len(line) - len(line.lstrip(" "))
            if line[indent] == "\t":
                self._fail("a line is indented with a tab", n)
            self.lines.append((n, indent, line.strip()))

    def _fail(self, why: str, n: int | None = None):
        at = n or (self.lines[min(self.i, len(self.lines) - 1)][0] if self.lines else 1)
        raise ValueError(f"the YAML can't be read: {why} (line {at})")

    def read(self):
        if not self.lines:
            return None
        out = self._block(self.lines[0][1], 0)
        if self.i < len(self.lines):
            self._fail("unexpected indentation")
        return out

    def _at(self, indent: int, item: bool) -> bool:
        """Whether the current line has this indentation and is, or isn't, a list item."""
        if self.i >= len(self.lines) or self.lines[self.i][1] != indent:
            return False
        return (self.lines[self.i][2] == "-" or self.lines[self.i][2].startswith("- ")) == item

    def _block(self, indent: int, depth: int):
        if depth > 20:
            self._fail("it's nested too deeply")
        n, _, text = self.lines[self.i]
        if self._at(indent, item=True):
            return self._list(indent, depth)
        if KEY.match(text):
            return self._map(indent, depth)
        self.i += 1
        return self._scalar(text, n)

    def _list(self, indent: int, depth: int) -> list:
        out = []
        while self._at(indent, item=True):
            n, _, text = self.lines[self.i]
            rest = text[1:].lstrip()
            if rest:      # what follows the dash is a block of its own, indented to where it starts
                inner = indent + len(text) - len(rest)
                self.lines[self.i] = (n, inner, rest)
                out.append(self._block(inner, depth + 1))
                continue
            self.i += 1
            deeper = self.i < len(self.lines) and self.lines[self.i][1] > indent
            out.append(self._block(self.lines[self.i][1], depth + 1) if deeper else None)
        return out

    def _map(self, indent: int, depth: int) -> dict:
        out = {}
        while self._at(indent, item=False):
            n, _, text = self.lines[self.i]
            found = KEY.match(text)
            if not found:
                self._fail(f"expected 'name: value', not '{text[:40]}'")
            key, rest = found[1], (found[2] or "").strip()
            key = json.loads(key) if key[0] == '"' else key[1:-1].replace("''", "'") if key[0] == "'" else key
            if key in out:
                self._fail(f"'{key}' is there twice")
            self.i += 1
            if rest:
                out[key] = self._scalar(rest, n)
            elif self.i < len(self.lines) and (self.lines[self.i][1] > indent or self._at(indent, item=True)):
                out[key] = self._block(self.lines[self.i][1], depth + 1)
            else:
                out[key] = None
        if self.i < len(self.lines) and self.lines[self.i][1] > indent:
            self._fail("unexpected indentation")
        return out

    def _scalar(self, text: str, n: int):
        value, rest = self._flow(text, n, inside=False)
        if rest.strip():
            self._fail(f"unexpected '{rest.strip()[:20]}'", n)
        return value

    def _flow(self, text: str, n: int, inside: bool, depth: int = 0):
        """(the value at the start of the text, what's left of it)"""
        text = text.lstrip()
        start = text[:1]
        if depth > 20:
            self._fail("it's nested too deeply", n)
        if start == '"':
            m = re.match(r'"(?:[^"\\]|\\.)*"', text)
            try:
                return json.loads(m[0]), text[m.end():]
            except (TypeError, ValueError):
                self._fail("the text in double quotes isn't complete", n)
        if start == "'":
            m = re.match(r"'((?:[^']|'')*)'", text)
            if not m:
                self._fail("the text in single quotes isn't complete", n)
            return m[1].replace("''", "'"), text[m.end():]
        if start and start in "[{":
            return self._collection(text, n, depth)
        if start and start in "&*!|>%@`":
            self._fail(f"'{start}' isn't supported here; put the text in quotes", n)
        m = re.match(r"(?:[^,\[\]{}:]|:(?=\S))*" if inside else r".*", text)
        plain = m[0].strip()
        if not inside and re.search(r":\s", plain):
            self._fail("text with ': ' in it needs quotes", n)
        return _typed(plain), text[m.end():]

    def _collection(self, text: str, n: int, depth: int):
        closing, out = ("]", []) if text[0] == "[" else ("}", {})
        rest = text[1:].lstrip()
        while not rest.startswith(closing):
            if not rest:
                self._fail(f"a '{text[0]}' isn't closed on the same line", n)
            value, rest = self._flow(rest, n, True, depth + 1)
            rest = rest.lstrip()
            if closing == "}":
                if not rest.startswith(":"):
                    self._fail("expected {name: value}", n)
                out[str(value)], rest = self._flow(rest[1:], n, True, depth + 1)
                rest = rest.lstrip()
            else:
                out.append(value)
            if rest.startswith(","):
                rest = rest[1:].lstrip()
            elif not rest.startswith(closing):
                self._fail("a ',' or a closing bracket is missing", n)
        return out, rest[1:]


def _uncomment(line: str) -> str:
    quote, escaped = None, False
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if quote == "'":
            if c == "'":
                if i + 1 < n and line[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        elif quote == '"':
            if c == '"' and not escaped:
                quote = None
            escaped = c == "\\" and not escaped
        elif c in "'\"" and (i == 0 or line[i - 1] in " [{,:"):
            quote, escaped = c, False
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
        i += 1
    return line


def _typed(x: str):
    if x in ("", "~", "null", "Null", "NULL"):
        return None
    if x in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return x.lower() == "true"
    if re.fullmatch(r"[-+]?(0|[1-9]\d*)", x):
        return int(x)
    if re.fullmatch(r"[-+]?(0|[1-9]\d*)?\.\d+([eE][-+]?\d+)?", x):
        return float(x)
    return x
