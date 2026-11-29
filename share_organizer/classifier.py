"""Category policy matching (compatible with category.yaml)."""
from __future__ import annotations

from typing import Any

from .models import MediaInfo

# 可视化编辑器中可勾选的分类条件值。取值来自 TMDB 实际会返回的
# genre_ids / origin_country / original_language，避免条件写错后永不命中。
CATEGORY_FIELDS: tuple[tuple[str, str], ...] = (
    ("genre_ids", "类型"),
    ("origin_country", "国家地区"),
    ("original_language", "语言"),
    ("title", "标题包含"),
)

CATEGORY_FIELD_OPTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "genre_ids": (
        ("28", "动作"), ("12", "冒险"), ("16", "动画"), ("35", "喜剧"),
        ("80", "犯罪"), ("99", "纪录片"), ("18", "剧情"), ("10751", "家庭"),
        ("14", "奇幻"), ("36", "历史"), ("27", "恐怖"), ("10402", "音乐"),
        ("9648", "悬疑"), ("10749", "爱情"), ("878", "科幻"),
        ("10770", "电视电影"), ("53", "惊悚"), ("10752", "战争"), ("37", "西部"),
        ("10759", "动作冒险"), ("10762", "儿童"), ("10763", "新闻"),
        ("10764", "综艺"), ("10765", "科幻奇幻"), ("10766", "肥皂剧"),
        ("10767", "谈话"), ("10768", "战争政治"),
    ),
    "origin_country": (
        ("CN", "中国大陆"), ("TW", "中国台湾"), ("HK", "中国香港"),
        ("JP", "日本"), ("KR", "韩国"), ("KP", "朝鲜"),
        ("US", "美国"), ("GB", "英国"), ("UK", "英国"),
        ("FR", "法国"), ("DE", "德国"), ("IT", "意大利"), ("ES", "西班牙"),
        ("NL", "荷兰"), ("PT", "葡萄牙"), ("RU", "俄罗斯"),
        ("CA", "加拿大"), ("AU", "澳大利亚"), ("NZ", "新西兰"),
        ("IN", "印度"), ("TH", "泰国"), ("SG", "新加坡"), ("MY", "马来西亚"),
        ("ID", "印度尼西亚"), ("PH", "菲律宾"), ("VN", "越南"),
        ("BR", "巴西"), ("MX", "墨西哥"), ("AR", "阿根廷"),
        ("TR", "土耳其"), ("IL", "以色列"), ("AE", "阿联酋"), ("SA", "沙特"),
        ("SE", "瑞典"), ("NO", "挪威"), ("DK", "丹麦"), ("FI", "芬兰"),
        ("PL", "波兰"), ("CZ", "捷克"), ("AT", "奥地利"), ("CH", "瑞士"),
        ("BE", "比利时"), ("IE", "爱尔兰"), ("ZA", "南非"), ("EG", "埃及"),
        ("GR", "希腊"), ("HU", "匈牙利"), ("RO", "罗马尼亚"),
        ("UA", "乌克兰"), ("IS", "冰岛"), ("LU", "卢森堡"),
    ),
    "original_language": (
        ("zh", "中文"), ("cn", "中文"), ("bo", "藏语"), ("za", "壮语"),
        ("en", "英语"), ("ja", "日语"), ("ko", "韩语"), ("fr", "法语"),
        ("de", "德语"), ("es", "西班牙语"), ("it", "意大利语"),
        ("pt", "葡萄牙语"), ("ru", "俄语"), ("th", "泰语"), ("hi", "印地语"),
        ("ar", "阿拉伯语"), ("tr", "土耳其语"), ("nl", "荷兰语"),
        ("sv", "瑞典语"), ("no", "挪威语"), ("da", "丹麦语"), ("fi", "芬兰语"),
        ("pl", "波兰语"), ("cs", "捷克语"), ("el", "希腊语"), ("he", "希伯来语"),
        ("id", "印度尼西亚语"), ("vi", "越南语"), ("ms", "马来语"),
        ("tl", "菲律宾语"), ("uk", "乌克兰语"), ("ro", "罗马尼亚语"),
        ("hu", "匈牙利语"),
    ),
}


def category_option_view() -> dict[str, Any]:
    """Structured options consumed by the visual category editor."""
    return {
        "fields": [[key, label] for key, label in CATEGORY_FIELDS],
        "options": {
            key: [{"value": value, "label": label} for value, label in values]
            for key, values in CATEGORY_FIELD_OPTIONS.items()
        },
    }


def validate_category_values(policy: dict[str, Any]) -> list[str]:
    """Reject condition values that TMDB can never produce."""
    errors: list[str] = []
    for media_type in ("movie", "tv"):
        group = policy.get(media_type) or {}
        if not isinstance(group, dict):
            continue
        for rule_name, rule in group.items():
            if not isinstance(rule, dict):
                continue
            for key, raw in rule.items():
                if key not in CATEGORY_FIELD_OPTIONS:
                    continue
                allowed = {v.lower() for v, _ in CATEGORY_FIELD_OPTIONS[key]}
                label = dict(CATEGORY_FIELDS).get(str(key), str(key))
                for token in _split_values(raw):
                    if token.lower() not in allowed:
                        errors.append(
                            "分类「%s」的 %s 取值「%s」不合法（可选：%s）"
                            % (
                                rule_name, label, token,
                                "、".join(v for v, _ in CATEGORY_FIELD_OPTIONS[key]),
                            )
                        )
    return errors


def _split_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value]
    return [v.strip() for v in str(value).replace(",", " ").split() if v.strip()]


def _match_condition(info: MediaInfo, key: str, expected: Any) -> bool:
    wanted = _split_values(expected)
    if not wanted:
        return True
    actual: list[str]
    if key == "genre_ids":
        actual = [str(g) for g in info.genre_ids]
    elif key == "origin_country":
        actual = [c.upper() for c in info.origin_country]
    elif key == "original_language":
        actual = [info.original_language.lower()]
    elif key == "title":
        actual = [info.title.lower()]
    else:
        return True
    return any(w.strip().upper() in [a.upper() for a in actual] for w in wanted)


def category_dir(category: dict[str, Any] | None) -> str:
    """Return the strm directory for a matched category.

    The visual editor writes the user-facing "目标目录" into ``path``; the
    rule name (``name``) is only a display label. Prefer ``path`` so a
    multi-level target such as ``电视剧/国产剧`` is honored, and fall back to
    the rule name for rules saved by older versions that had no ``path``.
    """
    if not category:
        return ""
    target = str(category.get("path") or "").strip()
    if target:
        return target
    return str(category.get("name") or "").strip()


def classify(policy: dict[str, Any], info: MediaInfo) -> dict[str, Any] | None:
    """Return the matched category dict (with 'name' injected) or None."""
    group = policy.get(info.media_type) or {}
    if not isinstance(group, dict):
        return None
    for name, rule in group.items():
        if not isinstance(rule, dict):
            continue
        matched = all(
            _match_condition(info, key, value)
            for key, value in rule.items()
            if key not in ("cid", "cid123", "path", "name")
        )
        if matched:
            result = dict(rule)
            result["name"] = name
            return result
    return None
