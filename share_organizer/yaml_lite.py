"""A tiny YAML reader/writer for the subset used by this project.

Supports: mappings, sequences, scalars (str/int/bool/null), inline lists,
inline mappings, comments and block scalars are not needed here.
Keeps zero third-party dependencies so the project runs anywhere Python does.
"""
from __future__ import annotations

import re
from typing import Any


def _strip_comment(line: str) -> str:
    # remove a trailing comment that is outside quotes
    out, quote = [], None
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def _scalar(text: str) -> Any:
    text = text.strip()
    if not text:
        return ""
    if text[0] in "\"'" and text[-1] == text[0] and len(text) >= 2:
        return text[1:-1]
    low = text.lower()
    if low in ("null", "~"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if re.fullmatch(r"[-+]?\d+", text):
        return int(text)
    if re.fullmatch(r"[-+]?\d+\.\d+", text):
        return float(text)
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_scalar(p) for p in re.split(r",(?![^\[\]]*\])", inner)]
    if text.startswith("{") and text.endswith("}"):
        inner = text[1:-1].strip()
        result: dict[str, Any] = {}
        if inner:
            for part in re.split(r",(?![^\[\]]*\])", inner):
                if ":" in part:
                    k, v = part.split(":", 1)
                    result[str(_scalar(k))] = _scalar(v)
        return result
    return text


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def loads(text: str) -> Any:
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        cleaned = _strip_comment(raw)
        if not cleaned.strip():
            continue
        lines.append((_indent(cleaned), cleaned.strip()))

    if not lines:
        return {}

    def parse(index: int, indent: int) -> tuple[Any, int]:
        if index >= len(lines):
            return None, index
        is_seq = lines[index][1].startswith("- ")
        container: Any = [] if is_seq else {}
        while index < len(lines):
            current_indent, content = lines[index]
            if current_indent < indent:
                break
            if current_indent > indent:
                # tolerate inconsistent indentation by skipping back to parent
                break
            if is_seq:
                if not content.startswith("- "):
                    break
                item_text = content[2:].strip()
                if not item_text:
                    value, index = parse(index + 1, lines[index + 1][0] if index + 1 < len(lines) else indent + 2)
                    container.append(value)
                elif ":" in item_text and not item_text.startswith(("{", "[")):
                    key, val = item_text.split(":", 1)
                    entry: dict[str, Any] = {}
                    if val.strip():
                        entry[key.strip()] = _scalar(val)
                        index += 1
                    else:
                        entry[key.strip()], index = parse(index + 1, lines[index + 1][0] if index + 1 < len(lines) else indent + 4)
                    while index < len(lines) and lines[index][0] > current_indent and ":" in lines[index][1]:
                        sub_key, sub_val = lines[index][1].split(":", 1)
                        if sub_val.strip():
                            entry[sub_key.strip()] = _scalar(sub_val)
                            index += 1
                        else:
                            entry[sub_key.strip()], index = parse(index + 1, lines[index + 1][0] if index + 1 < len(lines) else indent + 4)
                    container.append(entry)
                else:
                    container.append(_scalar(item_text))
                    index += 1
            else:
                if content.startswith("- "):
                    break
                if ":" not in content:
                    index += 1
                    continue
                key, val = content.split(":", 1)
                key = key.strip()
                if val.strip():
                    container[key] = _scalar(val)
                    index += 1
                else:
                    if index + 1 < len(lines) and lines[index + 1][0] > current_indent:
                        container[key], index = parse(index + 1, lines[index + 1][0])
                    else:
                        container[key] = None
                        index += 1
        return container, index

    result, _ = parse(0, lines[0][0])
    return result


def load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return loads(handle.read())
