"""Washing (deduplication) policy, compatible with tidy.yaml.

Modes: coexist / skip / replace / max_size / min_size / latest
Scope: all (one winner overall) / group (one winner per version group)
priority_level: ordered list of variable conditions, first match wins.
"""
from __future__ import annotations

import re
from typing import Any

from .models import MediaInfo

# 洗版条件只使用标准字段；4K 统一写作 2160p。
# 取值来自识别器实际会产出的结果，页面用复选框勾选，后端保存时校验。
WASH_FIELD_OPTIONS: dict[str, tuple[str, ...]] = {
    "resolution": ("2160p", "1080p", "720p", "480p"),
    "videoFormat": ("Remux", "UHD BluRay", "UHD", "BluRay", "WEB-DL", "WEBRip", "HDTV", "DVDRip"),
    "effect": ("DV", "HDR", "HDR10", "HDR10+", "HDR DV", "HDR10 DV", "HDR10+ DV"),
}

OPTION_LABELS: dict[str, str] = {
    "resolution": "分辨率",
    "videoFormat": "来源",
    "effect": "特效",
}

# 兼容早期规则文本：读进来、存回去时都改成标准字段。
_FIELD_ALIASES: dict[str, str] = {
    "resource_pix": "resolution",
    "resource_effect": "effect",
    "resource_team": "releaseGroup",
}
_ALIAS_LINE = re.compile(
    r"^(\s*(?:-\s*)?)(resolution|resource_pix|resource_effect|resource_team)(\s*:\s*)(.*)$"
)
_PIX_ALTERNATES = re.compile(r"(?i)2160p\s*,\s*4k|4k\s*,\s*2160p")
_PIX_4K = re.compile(r"(?<![A-Za-z0-9])4[kK](?![A-Za-z0-9])")


def _canonical_pix(value: Any) -> str:
    text = _PIX_ALTERNATES.sub("2160p", str(value))
    return _PIX_4K.sub("2160p", text)


def normalize_tidy_text(text: str) -> str:
    """Rewrite legacy condition keys/values to the single supported spelling."""
    text = str(text or "")
    ends_with_newline = text.endswith("\n")
    lines: list[str] = []
    for line in text.splitlines():
        match = _ALIAS_LINE.match(line)
        if not match:
            lines.append(line)
            continue
        prefix, key, sep, value = match.groups()
        key = _FIELD_ALIASES.get(key, key)
        if key == "resolution":
            value = _canonical_pix(value)
        lines.append(prefix + key + sep + value)
    result = "\n".join(lines)
    return result + ("\n" if ends_with_newline else "")


def normalize_policy_keys(policies: dict[str, Any]) -> dict[str, Any]:
    """Normalize parsed YAML before feeding the editor or validation."""
    if not isinstance(policies, dict):
        return {}
    result: dict[str, Any] = {}
    for name, policy in policies.items():
        if not isinstance(policy, dict):
            result[name] = policy
            continue
        clean = dict(policy)
        levels = clean.get("priority_level")
        if isinstance(levels, list):
            new_levels: list[Any] = []
            for level in levels:
                if not isinstance(level, dict):
                    new_levels.append(level)
                    continue
                entry: dict[str, Any] = {}
                for key, value in level.items():
                    key = _FIELD_ALIASES.get(str(key), str(key))
                    if key == "resolution":
                        value = _canonical_pix(value)
                    entry[key] = value
                new_levels.append(entry)
            clean["priority_level"] = new_levels
        result[name] = clean
    return result


def _condition_tokens(expected: str) -> tuple[list[str], list[str]]:
    """Split a condition into (included, excluded) lowercase tokens."""
    included: list[str] = []
    excluded: list[str] = []
    for part in str(expected).split(","):
        token = part.strip()
        if not token:
            continue
        if token.startswith("!"):
            excluded.append(token[1:].strip().lower())
        else:
            included.append(token.lower())
    return included, excluded


def _condition_match(value: str, expected: str) -> bool:
    """Support comma alternatives and per-value '!' negation."""
    included, excluded = _condition_tokens(expected)
    actual = str(value).strip().lower()
    if actual in excluded:
        return False
    return actual in included if included else True


def validate_priority_values(policies: dict[str, Any]) -> list[str]:
    """Return human-readable errors for values outside controlled vocabularies."""
    errors: list[str] = []
    if not isinstance(policies, dict):
        return errors
    for policy_name, policy in policies.items():
        if not isinstance(policy, dict):
            continue
        levels = policy.get("priority_level") or []
        if not isinstance(levels, list):
            continue
        for index, level in enumerate(levels):
            if not isinstance(level, dict):
                continue
            for key, raw in level.items():
                options = WASH_FIELD_OPTIONS.get(str(key))
                if not options:
                    continue
                allowed = {o.lower() for o in options}
                included, excluded = _condition_tokens(str(raw))
                for token in included + excluded:
                    if token.lower() not in allowed:
                        label = OPTION_LABELS.get(str(key), str(key))
                        errors.append(
                            "策略「%s」优先级 #%d 的 %s 取值「%s」不合法（可选：%s）"
                            % (policy_name, index + 1, label, token, "、".join(options))
                        )
    return errors


def rule_level(info: MediaInfo, policy: dict[str, Any]) -> int:
    """Return priority rank: lower number = higher priority. 999 = no priority."""
    media_type = policy.get("media_type")
    if media_type and str(media_type).lower() != info.media_type:
        return 999
    category = policy.get("category")
    if category:
        cats = [c.strip() for c in str(category).split(",")]
        current = getattr(info, "category_name", "") or ""
        if current and current not in cats:
            return 999
    levels = policy.get("priority_level") or []
    if not isinstance(levels, list):
        return 999
    variables = info.as_vars()
    for index, level in enumerate(levels):
        if not isinstance(level, dict):
            continue
        ok = True
        for key, expected in level.items():
            actual = str(variables.get(key, "") or "")
            if not _condition_match(actual, str(expected)):
                ok = False
                break
        if ok:
            return index
    return 999


def mode_of(policy: dict[str, Any]) -> str:
    return str(policy.get("mode") or "coexist").lower()


def select_winners(
    candidates: list[tuple[str, MediaInfo, int]],
    policies: dict[str, Any],
) -> dict[str, bool]:
    """Return {file_id: keep}. candidates = [(file_id, info, size)]."""
    keep = {fid: True for fid, _, _ in candidates}
    if not candidates:
        return keep

    # Group key: media identity; when scope=group also split by version bucket
    def identity(info: MediaInfo) -> str:
        # Movies: same title/tmdb are competing versions.
        # TV: each episode is its own identity; only versions of the SAME
        # episode compete, otherwise S01E02 would be washed by S01E01.
        base = "%s|%s|S%02d" % (info.title or info.tmdb_id, info.media_type, info.season_num or 0)
        if info.episode_num is not None:
            base += "E%04d" % info.episode_num
        return base

    policies_by_type: dict[str, list[dict[str, Any]]] = {}
    for name, policy in policies.items():
        if not isinstance(policy, dict):
            continue
        p = dict(policy)
        p["name"] = name
        media_type = str(p.get("media_type") or "all")
        policies_by_type.setdefault(media_type, []).append(p)
    for group in policies_by_type.values():
        group.sort(key=lambda p: (rule_level(candidates[0][1], p), 0 if "priority_level" in p else 1))

    groups: dict[str, list[tuple[str, MediaInfo, int]]] = {}
    for fid, info, size in candidates:
        groups.setdefault(identity(info), []).append((fid, info, size))

    for key, members in groups.items():
        applicable = (policies_by_type.get(members[0][1].media_type) or []) + (policies_by_type.get("all") or [])
        for policy in applicable:
            mode = mode_of(policy)
            if mode == "coexist":
                break
            if mode == "skip":
                for fid, _, _ in members[1:]:
                    keep[fid] = False
                break
            if mode in ("max_size", "min_size", "latest"):
                ranked = sorted(
                    members,
                    key=lambda m: (m[2] if mode != "latest" else 0, m[0]),
                    reverse=(mode == "max_size"),
                )
                if mode == "latest":
                    ranked = sorted(members, key=lambda m: m[0], reverse=True)
                for fid, _, _ in ranked[1:]:
                    keep[fid] = False
                break
            if mode == "replace":
                scored = sorted(members, key=lambda m: rule_level(m[1], policy))
                best_level = rule_level(scored[0][1], policy)
                if best_level >= 999:
                    # no priority matched -> keep first and drop rest
                    winners = [scored[0]]
                else:
                    winners = [m for m in scored if rule_level(m[1], policy) == best_level]
                    if len(winners) > 1:
                        winners = [max(winners, key=lambda m: m[2])]
                winner_ids = {m[0] for m in winners}
                for fid, _, _ in members:
                    keep[fid] = fid in winner_ids
                if policy.get("scope") != "group":
                    break
            else:
                break
    return keep
