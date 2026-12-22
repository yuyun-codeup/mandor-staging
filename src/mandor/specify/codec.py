"""Strict, bounded data reader for the documented Spec Kit 1.0 subset.

No YAML constructors or implicit date/number conversions, aliases, includes, expressions,
object deserialization, external paths, or executable extensions are supported.
"""

from __future__ import annotations

import json
import re

MAX_BYTES = 32_768
MAX_NODES = 512
MAX_DEPTH = 12
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z", re.ASCII)
_PLAIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,255}\Z", re.ASCII)
_AMBIGUOUS = re.compile(r"(?:null|yes|no|on|off|y|n|true|false|[-+]?[0-9].*)\Z", re.IGNORECASE)


class SpecifyError(ValueError):
    """A bounded public diagnostic; never reflects raw input or filesystem paths."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def reject(code: str = "invalid_document") -> None:
    raise SpecifyError(code)


def _mapping(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            reject("duplicate_key")
        result[key] = value
    return result


def _scalar(text: str) -> object:
    if text.startswith('"'):
        try:
            value = json.loads(text)
        except (ValueError, RecursionError):
            reject("unsupported_yaml")
        if type(value) is not str:
            reject("unsupported_yaml")
        return value
    if text.startswith("'") and re.fullmatch(r"'(?:[^'\n]|'')*'", text):
        return text[1:-1].replace("''", "'")
    if text.startswith("[") and text.endswith("]"):
        # Only scalar flow lists; no nested collections or quoted commas in this dialect.
        content = text[1:-1].strip()
        if not content:
            return []
        pieces = content.split(",")
        if len(pieces) > MAX_NODES or any(not _PLAIN.fullmatch(p.strip()) for p in pieces):
            reject("unsupported_yaml")
        return [_scalar(p.strip()) for p in pieces]
    if text in {"true", "false"}:
        return text == "true"
    if _PLAIN.fullmatch(text) and not _AMBIGUOUS.fullmatch(text):
        return text
    reject("unsupported_yaml")


def _yaml(text: str) -> object:
    tokens: list[tuple[int, str]] = []
    for line in text.split("\n"):
        if not line.strip() or line.lstrip(" ").startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        raw = line[indent:].rstrip(" ")
        if "\t" in line or indent % 2 or indent > 2 * MAX_DEPTH or len(tokens) >= MAX_NODES:
            reject("document_limit")
        if raw.startswith("- ") and re.match(r"[A-Za-z_][A-Za-z0-9_-]*:( |$)", raw[2:]):
            tokens.extend(((indent, "-"), (indent + 2, raw[2:])))
        else:
            tokens.append((indent, raw))

    def node(i: int, level: int) -> tuple[object, int]:
        if i >= len(tokens) or tokens[i][0] != level or level > 2 * MAX_DEPTH:
            reject("unsupported_yaml")
        seq = tokens[i][1] == "-" or tokens[i][1].startswith("- ")
        rows, entries = [], []
        while i < len(tokens) and tokens[i][0] == level:
            token = tokens[i][1]
            i += 1
            if seq:
                if token != "-" and not token.startswith("- "):
                    reject("unsupported_yaml")
                value = token[1:].strip()
            else:
                key, colon, tail = token.partition(":")
                if not colon or not _KEY.fullmatch(key) or (tail and not tail.startswith(" ")):
                    reject("unsupported_yaml")
                value = tail.strip()
            if not value:
                datum, i = node(i, level + 2)
            else:
                datum = _scalar(value)
            if seq:
                rows.append(datum)
            else:
                entries.append((key, datum))
        return (rows if seq else _mapping(entries)), i

    root, end = node(0, 0)
    if end != len(tokens):
        reject("unsupported_yaml")
    return root


def _check_tree(root: object) -> None:
    todo = [(1, root)]
    count = 0
    while todo:
        depth, item = todo.pop()
        count += 1
        if depth > MAX_DEPTH or count > MAX_NODES:
            reject("document_limit")
        if type(item) is dict:
            if any(not _KEY.fullmatch(key) for key in item):
                reject()
            todo.extend((depth + 1, val) for val in item.values())
        elif type(item) is list:
            todo.extend((depth + 1, val) for val in item)
        elif type(item) is str:
            if len(item) > 512 or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in item):
                reject()
        elif type(item) is not bool:
            reject()


def decode(raw: bytes | str) -> dict:
    if type(raw) not in {bytes, str} or len(raw) > MAX_BYTES:
        reject("document_limit")
    try:
        data = raw.encode("utf-8", "strict") if isinstance(raw, str) else raw
        if len(data) > MAX_BYTES:
            reject("document_limit")
        text = data.decode("utf-8", "strict").replace("\r\n", "\n")
        if any(ord(c) < 32 and c not in "\n\t" for c in text):
            reject()
        if text.lstrip().startswith(("{", "[")):
            root = json.loads(text, object_pairs_hook=_mapping)
        else:
            root = _yaml(text)
    except SpecifyError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise SpecifyError("invalid_document") from None
    _check_tree(root)
    if type(root) is not dict:
        reject()
    return root


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
