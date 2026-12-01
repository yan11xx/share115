"""TMDB-first media recognition.

Filename parsing supplies hints (title/year/season/episode/resource tags);
TMDB is the authoritative source for identity and metadata. Without a TMDB
match a file is unrecognized and must not produce a strm.
"""
from __future__ import annotations

import copy
import json
import re
import urllib.request
from typing import Any

from .config import RecognizeConfig
from .models import MediaInfo, ShareFile
from .config import ProxyConfig
from .tmdb import TmdbClient


class Recognizer:
    def __init__(self, config: RecognizeConfig, tmdb_client: TmdbClient | None = None,
                 proxy: ProxyConfig | None = None):
        self.config = config
        self.tmdb = tmdb_client
        if self.tmdb is None and config.mode == "tmdb":
            candidate = TmdbClient(config, proxy=proxy)
            if candidate.configured:
                self.tmdb = candidate
        self._replacements = self._parse_replacements(config.words_replace)

    @staticmethod
    def _parse_replacements(lines: list[str]) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#") or "=>" not in line:
                continue
            src, dst = line.split("=>", 1)
            pairs.append((src.strip(), dst.strip()))
        return pairs

    def apply_replacements(self, name: str) -> str:
        for src, dst in self._replacements:
            try:
                name = re.sub(src, dst, name, flags=re.IGNORECASE)
            except re.error:
                name = name.replace(src, dst)
        return name

    # 文件夹名里这些标签只描述画质/编码，不能进入 TMDB 搜索词
    FOLDER_TECH_TOKENS = frozenset({
        "4K", "2160P", "2160", "1080P", "1080I", "1080", "720P", "480P",
        "DV", "DOVI", "DOLBYVISION", "HDR", "HDR10", "原盘", "原盤", "REMUX",
        "BLURAY", "BLUERAY", "WEB-DL", "WEBDL", "WEBRIP", "HDTV", "DVDRIP",
        "HEVC", "X265", "H265", "X264", "H264", "AVC", "AV1",
        "AAC", "EAC3", "DDP5.1", "AC3", "FLAC", "DTS", "TRUEHD",
        "CHS", "CHT", "BIG5", "GB", "中字", "国配", "字幕组", "全季", "完结",
    })

    def clean_folder_name(self, folder: str) -> str:
        """把上级文件夹名清洗成可搜索的线索：保留剧名/年份/tmdb ID，丢掉画质标签。"""
        text = self.apply_replacements(folder or "")

        def _keep_block(match: re.Match[str]) -> str:
            inner = match.group(1).strip()
            if re.fullmatch(r"(?:19|20)\d{2}", inner):
                return " " + inner + " "
            if re.search(r"tmdb[-=]?\s*\d+", inner, re.IGNORECASE):
                return " " + inner + " "
            return " "

        # 【4K DV】/[1080P 原盘]/(Dolby Vision) 整块丢弃；(2026) 保留
        text = re.sub(r"[\[【（(]([^\]】）)]*)[\]】）)]", _keep_block, text)
        kept: list[str] = []
        for part in re.split(r"([.\s_\-]+)", text):
            if not part:
                continue
            if re.fullmatch(r"[.\s_\-]+", part):
                kept.append(" ")
                continue
            token = part.strip()
            upper = token.upper()
            if upper in self.FOLDER_TECH_TOKENS or re.fullmatch(r"\d{2,3}FPS", upper):
                continue
            kept.append(token)  # 含 tmdb=1234 / {tmdb-1234}，交给 _parse_hints 提取
        return re.sub(r"\s+", " ", " ".join(kept)).strip(" .-_")

    @staticmethod
    def _folder_candidates(path: str) -> list[str]:
        """父目录从近到远（Season 目录没有片名，_has_identity 会自动跳过）。"""
        parts = [p for p in (path or "").replace("\\", "/").split("/") if p]
        return list(reversed(parts))[:3]

    @staticmethod
    def _has_identity(text: str) -> bool:
        if len((text or "").strip()) < 2:
            return False
        if re.search(r"tmdb[-=]?\s*\d+", text, re.IGNORECASE):
            return True
        core = re.sub(r"(?:19|20)\d{2}", "", text)
        core = re.sub(r"[Ss]eason\s*\d+|[Ss]\d{1,2}|第\s*\d+\s*季", "", core, flags=re.IGNORECASE)
        core = re.sub(r"[\s.\-_（）()\[\]【】]+", "", core)
        return len(core) >= 2

    @staticmethod
    def _merge_folder_info(info: MediaInfo, folder: MediaInfo) -> MediaInfo:
        """文件名失败后的合并：身份线索取文件夹，季集/技术字段保留文件名里的。"""
        merged = copy.deepcopy(info)
        # 文件名里的 ID 已经匹配失败，清掉避免继续干扰文件夹线索
        merged.tmdb_id = folder.tmdb_id or ""
        if folder.title:
            merged.title = folder.title
        if folder.year:
            merged.year = folder.year
        if folder.media_type:
            if merged.media_type not in ("movie", "tv") or (
                folder.media_type == "tv" and merged.media_type == "movie"
            ):
                merged.media_type = folder.media_type
        if folder.season_num is not None:
            merged.season_num = folder.season_num
        if folder.episode_num is not None and merged.episode_num is None:
            merged.episode_num = folder.episode_num
        merged.recognize_error = ""
        return merged

    def recognize(self, file: ShareFile) -> MediaInfo:
        name = self.apply_replacements(file.name)
        info = self._parse_hints(name, file.path or "")

        if self.config.mode == "tmdb":
            self._identify_tmdb(info)
            if not info.tmdb_verified:
                for folder in self._folder_candidates(file.path):
                    cleaned = self.clean_folder_name(folder)
                    if not self._has_identity(cleaned):
                        continue
                    folder_info = self._parse_hints(cleaned, "")
                    merged = self._merge_folder_info(info, folder_info)
                    self._identify_tmdb(merged)
                    if merged.tmdb_verified:
                        merged.recognize_hint = "parent_folder"
                        info = merged
                        break
                else:
                    info.recognize_error = (
                        (info.recognize_error or "TMDB 未返回匹配结果")
                        + "（文件名及上级文件夹均未匹配）"
                    )
        elif self.config.mode == "moviepilot" and self.config.moviepilot_url:
            self._enrich_moviepilot(info, file.name)
        else:
            info.recognize_source = "filename"
        return info

    def _parse_hints(self, name: str, path: str) -> MediaInfo:
        """从单个名称（文件名或文件夹名）里提取线索，不访问 TMDB。"""
        stem = re.sub(r"\.[^.]+$", "", name)  # drop extension
        info = MediaInfo()

        # explicit tmdb hint: tmdb=1234 or {tmdb-1234} or [tmdb=1234]
        match = re.search(r"(?:tmdb[-=]?\s*(\d+))", stem, re.IGNORECASE)
        if match:
            info.tmdb_id = match.group(1)

        # media type from season/episode markers
        se = re.search(r"[Ss](\d{1,2})[Ee](\d{1,4})", stem)
        se_cn = re.search(r"第\s*(\d+)\s*季\s*第\s*(\d+)\s*集", stem)
        ep_cn = re.search(r"第\s*(\d+)\s*集", stem)
        season_hint = re.search(r"[Ss]eason\s*(\d{1,2})", name + " " + (path or ""), re.IGNORECASE)
        standalone_s = re.search(r"(?:^|[.\s_\-])[Ss](\d{1,2})(?![\dEe])", name, re.IGNORECASE)
        if se:
            info.media_type = "tv"
            info.season_num, info.episode_num = int(se.group(1)), int(se.group(2))
        elif se_cn:
            info.media_type = "tv"
            info.season_num, info.episode_num = int(se_cn.group(1)), int(se_cn.group(2))
        elif season_hint:
            info.media_type = "tv"
            info.season_num = int(season_hint.group(1))
            info.episode_num = self._guess_episode(stem, ep_cn)
        elif standalone_s:
            info.media_type = "tv"
            info.season_num = int(standalone_s.group(1))
            info.episode_num = self._guess_episode(stem, ep_cn)
        elif ep_cn:
            info.media_type = "tv"
            info.season_num = 1
            info.episode_num = int(ep_cn.group(1))
        else:
            info.media_type = "movie"

        # year: prefer bracketed/parenthesised year, then a plain 19xx/20xx.
        # A title can itself be a year (1917, 2012); when another 19xx/20xx
        # follows it, that later one is the release year. Take the last hit
        # instead of the first so "12.1917.2019" does not become a 1917 film.
        bracketed = re.findall(r"[\[\(（{]\s*((?:19|20)\d{2})\s*[\]\)）}]", stem)
        plain = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", stem)
        year_candidates = bracketed or plain
        info.year = year_candidates[-1] if year_candidates else ""

        # title: strip common tags then take the leading segment
        title_part = stem
        if info.tmdb_id:
            title_part = re.sub(r"[\[\(（{]\s*tmdb[-=]?\s*\d+\s*[\]\)）}]", "", title_part, flags=re.IGNORECASE)
            title_part = re.sub(r"tmbd[-=]?\s*\d+", "", title_part, flags=re.IGNORECASE)
        title_part = re.sub(r"[\[\(（][^\]\)）]*[\]\)）]", " ", title_part)
        title_part = re.sub(r"\{[^{}]*\}", " ", title_part)
        if se:
            title_part = title_part[: se.start()]
        elif se_cn:
            title_part = title_part[: se_cn.start()]
        elif ep_cn and info.media_type == "tv":
            title_part = title_part[: ep_cn.start()]
        elif info.year:
            idx = stem.find(info.year)
            if idx > 0:
                title_part = stem[:idx]
            else:
                # A year-like token at position 0 is the title itself
                # (e.g. 1917.mkv), not a release year: keep just that token
                # and drop the quality tags that follow it.
                title_part = stem[:len(info.year)]
                info.year = ""
        # year is metadata, never part of the title handed to TMDB
        if info.year:
            title_part = re.sub(r"\b%s\b" % re.escape(info.year), " ", title_part)
        # "Iron.Man.2008" style names: dots separate words, not tags
        if "." in title_part and " " not in title_part:
            title_part = title_part.replace(".", " ")
        title_part = re.split(r"[\-_\[\(（{]", title_part)[0]
        # Season/S01 markers belong to metadata, not to the search title
        title_part = re.sub(r"[Ss]eason\s*\d{1,2}", " ", title_part, flags=re.IGNORECASE)
        title_part = re.sub(r"(?:^|[.\s_\-])[Ss]\d{1,2}(?![\dEe])", " ", title_part, flags=re.IGNORECASE)
        title_part = re.sub(r"\s+", " ", title_part).strip(" .-_")
        info.title = re.sub(r"\s*(?:第\s*\d+\s*[集季].*)$", "", title_part).strip()

        self.parse_technical(info, stem)
        # Files from 115 shares are often bare (S01E02.mkv) with every quality
        # tag living in the parent folder. Pull technical variables from there
        # too, without touching the TMDB identity.
        self.enrich_technical_from_path(info, path)
        return info

    # Platforms / streaming services recognized as a release group tag,
    # common platform tags used in release names.
    PLATFORM_TAG_RE = re.compile(
        r"(?<![A-Za-z0-9])(Baha|CR|B-Global|ABEMA|MyVideo|AMZN|KKTV|friDay|DSNP|"
        r"LINETV|Crunchyroll|IQ|Hulu|HQ|Paramount\+|LineTV|Disney\+|FriDay|HMAX|"
        r"MAX|NF|IQY|TX|WeTV|YT|YK|Migu|Mgtv|Bilibili|Sohu|Xigua|iTunes)(?![A-Za-z0-9])",
        re.IGNORECASE,
    )

    def enrich_technical_from_path(self, info: MediaInfo, path: str) -> None:
        """Fill empty technical variables from parent folder names (near -> far).

        Only fills what the filename did not provide, so explicit filename
        tags stay authoritative. Folder names keep their quality labels
        (we must NOT use clean_folder_name() here, which strips them).
        """
        for folder in self._folder_candidates(path):
            text = self.apply_replacements(folder)
            self.parse_technical(info, text, fill_only=True)

    @classmethod
    def parse_technical(cls, info: MediaInfo, stem: str, fill_only: bool = False) -> None:
        """Fill technical variables from a name (filename or parent folder).

        Extract technical fields: resolution, source,
        video/audio codec, effect, fps, group. TMDB never knows these.
        Used by normal recognition, by folder enrichment and by post-correction
        re-naming so a manually fixed identity keeps 4K/HDR/codec/team.
        """
        def put(attr: str, value: str) -> None:
            if not value:
                return
            if fill_only and getattr(info, attr, ""):
                return
            setattr(info, attr, value)

        upper = stem.upper()

        # resolution: explicit 2160/1080/720/480p first, then 4K/UHD
        res = re.search(r"(2160|1080|720|480)[pP]", stem)
        if res:
            pix = res.group(1).lower() + "p"
        elif re.search(r"(?<![A-Z0-9])(4K|UHD)(?![A-Z0-9])", upper):
            pix = "2160p"
        else:
            pix = ""
        put("resource_pix", "4k" if pix == "2160p" else pix)
        put("resolution", pix)

        fps = re.search(r"(?<!\d)(\d{2,3}(?:\.\d{1,2})?)FPS\b", upper)
        if fps:
            put("fps", fps.group(1).lower() + "fps")

        # source / quality: UHD BluRay original disk, Remux, WEB-DL ...
        source = ""
        if re.search(r"(?<![A-Z0-9])REMUX(?![A-Z0-9])", upper):
            source = "Remux"
        else:
            has_uhd = bool(re.search(r"(?<![A-Z0-9])UHD(?![A-Z0-9])", upper))
            has_bluray = bool(re.search(r"(?<![A-Z0-9])BLU[-_. ]?RAY(?![A-Z0-9])", upper))
            if has_uhd and has_bluray:
                source = "UHD BluRay"
            elif has_uhd:
                source = "UHD"
            elif has_bluray or re.search(r"(?<![A-Z0-9])(?:BDRIP|BRRIP)(?![A-Z0-9])", upper):
                source = "BluRay"
            elif re.search(r"(?<![A-Z0-9])WEB[-_. ]?DL(?![A-Z0-9])", upper) or "WEBDL" in upper:
                source = "WEB-DL"
            elif re.search(r"(?<![A-Z0-9])WEB[-_. ]?RIP(?![A-Z0-9])", upper) or "WEBRIP" in upper:
                source = "WEBRip"
            elif re.search(r"(?<![A-Z0-9])HDTV(?![A-Z0-9])", upper):
                source = "HDTV"
            elif re.search(r"(?<![A-Z0-9])DVD[-_. ]?RIP(?![A-Z0-9])", upper):
                source = "DVDRip"
        if source:
            put("video_format", source)
            put("resource_type", source)
            put("resource_version", "Remux" if source == "Remux" else "")

        # effect: DV / HDR10(+) / HDR, with DV+HDR kept as a combined label
        is_dv = re.search(r"(?:^|[\.\s\-_])(DV|DOVI|DOLBY\s?VISION)(?:$|[\.\s\-_])", upper)
        is_hdr = re.search(r"(?:^|[\.\s\-_])(HDR10\+|HDR10|HDR)(?:$|[\.\s\-_])", upper)
        hdr = is_hdr.group(1) if is_hdr else ""
        if is_dv and is_hdr:
            effect = f"{hdr} DV"
        elif is_dv:
            effect = "DV"
        else:
            effect = hdr
        if effect:
            put("resource_effect", effect)

        # video codec: normalized commercial name + bit depth
        if re.search(r"[HX][.\s]?265|HEVC", upper):
            codec = "HEVC"
        elif re.search(r"[HX][.\s]?264|AVC", upper):
            codec = "AVC"
        elif re.search(r"(?<![A-Z0-9])AV1(?![A-Z0-9])", upper):
            codec = "AV1"
        else:
            codec = ""
        bit = re.search(r"(\d{1,2})BIT", upper)
        bit_depth = f"{bit.group(1)}bit" if bit else ""
        if codec or bit_depth:
            put("video_codec", " ".join(x for x in (codec, bit_depth) if x))
        if codec:
            put("video_encode", "H.265" if codec == "HEVC" else ("H.264" if codec == "AVC" else codec))

        # audio codec + channel layout + audio track count
        if re.search(r"\b(\d+)\s?Audios?\b", upper):
            put("audio_count", re.search(r"\b(\d+)\s?Audios?\b", upper).group(1) + "Audios")
        elif re.search(r"\b(Multi|双语|多音轨|Dual[-_. ]?Audio)\b", upper):
            put("audio_count", "Multi")

        audio = ""
        if re.search(r"ATMOS", upper):
            audio = "Atmos"
        elif re.search(r"TRUEHD", upper):
            audio = "TrueHD"
        elif re.search(r"DTS-?HD(\s?MA)?", upper):
            audio = "DTS-HD"
        elif re.search(r"\bDTS\b", upper):
            audio = "DTS"
        elif re.search(r"DDP|EAC3|DOLBY\s?DIGITAL\+", upper):
            audio = "DDP"
        elif re.search(r"AC3|\bDD\b", upper):
            audio = "AC3"
        elif re.search(r"\bAAC\b", upper):
            audio = "AAC"
        elif re.search(r"\bFLAC\b", upper):
            audio = "FLAC"
        chan = re.search(r"(?<!\d)(7\.1|5\.1|2\.0)(?!\d)", stem)
        if chan:
            audio = " ".join(x for x in (audio, chan.group(1)) if x)
        if audio:
            put("audio_codec", audio)
            put("audio_encode", audio.split(" ")[0])

        # release group: "-WiKi" suffix or @group / platform tag
        team = re.search(r"-([A-Za-z0-9]+)\s*(?:\.[^.]+)?$", stem)
        if team and team.group(1).upper() not in ("CHS", "CHT", "GB", "BIG5"):
            put("resource_team", team.group(1))
            put("group", team.group(1))
        platforms = cls.PLATFORM_TAG_RE.findall(stem)
        if platforms:
            seen: list[str] = []
            for tag in platforms:
                normalized = tag.upper() if tag.upper() in ("CR", "NF", "HQ", "IQ", "TX", "YT", "YK") else tag
                if normalized not in seen:
                    seen.append(normalized)
            put("group", "@".join(seen))
            put("custom_regex_match", "@".join(seen))

    @staticmethod
    def _guess_episode(stem: str, ep_cn: re.Match[str] | None) -> int | None:
        if ep_cn:
            return int(ep_cn.group(1))
        match = re.search(r"[Ee](\d{1,4})(?!\d)", stem)
        return int(match.group(1)) if match else None

    # A leading 1-3 digit token separated by dots/spaces is often a batch
    # index added by the sharer ("01.The.Matrix.1999", "12.张三.2018").
    # Strip it only as a TMDB fallback: real titles such as "12 Strong",
    # "127 Hours" or "300" must match their unmodified query first.
    NUMERIC_PREFIX_RE = re.compile(r"^\s*\d{1,3}[.\s_\-]+(?=\S)")

    @classmethod
    def _title_candidates(cls, title: str) -> list[str]:
        candidates = [title]
        match = cls.NUMERIC_PREFIX_RE.match(title or "")
        if match:
            stripped = re.sub(r"\s+", " ", title[match.end():]).strip(" .-_")
            if len(stripped) >= 2 and stripped.lower() != (title or "").lower():
                candidates.append(stripped)
        return list(dict.fromkeys(candidates))

    def _identify_tmdb(self, info: MediaInfo) -> None:
        if self.tmdb is None:
            info.recognize_error = "TMDB 未配置：请填写 tmdb_api_key 或 tmdb_bearer_token"
            info.recognize_source = "filename"
            return
        details: dict[str, Any] | None = None
        if info.tmdb_id:
            details = self.tmdb.details(info.tmdb_id, info.media_type)
        if not details:
            for index, title in enumerate(self._title_candidates(info.title)):
                details = self.tmdb.search_best(title, info.year, info.media_type)
                if details:
                    if index:
                        info.recognize_hint = "stripped_numeric_prefix"
                    break
        if not details:
            info.recognize_error = "TMDB 未返回匹配结果"
            info.recognize_source = "filename"
            return
        info.tmdb_id = str(details.get("id") or info.tmdb_id)
        info.media_type = str(details.get("media_type") or ("tv" if details.get("name") else "movie"))
        info.title = str(details.get("title") or details.get("name") or info.title)
        date = str(details.get("release_date") or details.get("first_air_date") or "")
        if date:
            info.year = date[:4]
        info.genre_ids = [int(x) for x in (details.get("genre_ids") or []) if str(x).isdigit()]
        info.origin_country = [str(x) for x in (details.get("origin_country") or [])]
        info.original_language = str(details.get("original_language") or "")
        info.tmdb_verified = True
        info.recognize_source = "tmdb"
        info.recognize_error = ""

    def _enrich_moviepilot(self, info: MediaInfo, raw_name: str) -> None:
        url = "%s/api/v1/media/recognize" % self.config.moviepilot_url.rstrip("/")
        body = json.dumps({"name": raw_name}).encode("utf-8")
        req = urllib.request.Request(
            url, data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer %s" % self.config.moviepilot_token},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception:
            data = None
        if not isinstance(data, dict) or not data:
            info.recognize_error = "MoviePilot 识别失败"
            info.recognize_source = "filename"
            return
        info.title = str(data.get("title") or info.title)
        info.year = str(data.get("year") or info.year)
        info.tmdb_id = str(data.get("tmdb_id") or info.tmdb_id)
        info.media_type = str(data.get("type") or info.media_type)
        info.season_num = data.get("season") or info.season_num
        info.episode_num = data.get("episode") or info.episode_num
        info.genre_ids = list(data.get("genre_ids") or [])
        info.origin_country = list(data.get("origin_country") or [])
        info.original_language = str(data.get("original_language") or "")
        info.tmdb_verified = bool(info.tmdb_id)
        info.recognize_source = "moviepilot"
        info.recognize_error = ""

    def is_recognized(self, info: MediaInfo) -> bool:
        if not info.title or info.media_type not in ("movie", "tv"):
            return False
        if self.config.mode == "tmdb" and self.config.tmdb_require:
            # strict mode: only a confirmed TMDB identity counts
            return bool(info.tmdb_verified and info.tmdb_id)
        if self.config.mode == "moviepilot":
            return bool(info.tmdb_verified and info.tmdb_id)
        # offline / relaxed mode: filename hints are enough
        return bool(info.tmdb_id or info.year)
