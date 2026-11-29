"""Naming template engine.

Syntax:
  {var}              -> value of variable, empty if missing
  {var:02d}          -> format spec (e.g. season number)
  {var.replace(' ', '.')} -> one supported string method
  <...>              -> block: emitted only when all {vars} inside are non-empty

Example: "{title}.{year}<.{resource_pix}><.{resource_team}>"
"""
from __future__ import annotations

import re
from typing import Any

_TOKEN = re.compile(r"\{([^{}]+)\}")
_BLOCK = re.compile(r"<([^<>]*)>")


def _resolve_expression(expr: str, variables: dict[str, Any]) -> str:
    expr = expr.strip()
    # method calls: var.replace('a','b') / var.lower() / var.upper()
    method = re.match(r"^([\w]+)\.(replace|lower|upper)\((.*)\)$", expr)
    if method:
        name, func, args_text = method.groups()
        value = str(variables.get(name, "") or "")
        if func == "lower":
            return value.lower()
        if func == "upper":
            return value.upper()
        found = re.findall(r"""'([^']*)'|"([^"]*)" """.strip(), args_text)
        # Do not strip: spaces can be a meaningful argument, e.g. replace(' ', '.')
        parts = [a if a != "" else b for a, b in found]
        if len(parts) >= 2:
            return value.replace(parts[0], parts[1])
        return value
    # format spec: var:02d
    if ":" in expr:
        name, spec = expr.split(":", 1)
        value = variables.get(name.strip(), "")
        try:
            return format(value, spec.strip())
        except (ValueError, TypeError):
            return str(value or "")
    return str(variables.get(expr, "") or "")


def render(template: str, variables: dict[str, Any]) -> str:
    def block_replace(match: re.Match[str]) -> str:
        content = match.group(1)
        # block is emitted only when all referenced variables resolve non-empty
        filled = _TOKEN.sub(lambda m: _resolve_expression(m.group(1), variables), content)
        tokens = _TOKEN.findall(content)
        values = [_resolve_expression(t, variables) for t in tokens]
        if tokens and all(v == "" for v in values):
            return ""
        return filled

    text = _BLOCK.sub(block_replace, template)
    return _TOKEN.sub(lambda m: _resolve_expression(m.group(1), variables), text)


def sanitize(name: str) -> str:
    """Remove characters that are unsafe in filenames."""
    name = name.replace("/", "-").replace("\\", "-").replace(":", "：").replace("*", "").replace("?", "").replace('"', "").replace("<", "").replace(">", "").replace("|", "")
    return re.sub(r"\s+", " ", name).strip(" .")
