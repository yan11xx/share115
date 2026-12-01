"""Data models for organize records and their event history."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

# status values: success / unrecognized / unqualified / failed
STATUS_SUCCESS = "success"
STATUS_UNRECOGNIZED = "unrecognized"
STATUS_UNQUALIFIED = "unqualified"
STATUS_FAILED = "failed"

STATUSES = (STATUS_SUCCESS, STATUS_UNRECOGNIZED, STATUS_UNQUALIFIED, STATUS_FAILED)


@dataclass
class MediaInfo:
    """Recognized metadata for one media file."""

    title: str = ""
    year: str = ""
    tmdb_id: str = ""
    media_type: str = ""  # movie | tv
    season_num: int | None = None
    episode_num: int | None = None
    genre_ids: list[int] = field(default_factory=list)
    origin_country: list[str] = field(default_factory=list)
    original_language: str = ""
    # TMDB-first recognition: verified means metadata came from TMDB itself
    tmdb_verified: bool = False
    recognize_source: str = ""  # tmdb | moviepilot | filename
    recognize_hint: str = ""  # parent_folder when identity came from the parent directory
    recognize_error: str = ""
    resource_pix: str = ""
    fps: str = ""
    resource_type: str = ""
    resource_effect: str = ""
    resource_source: str = ""
    resource_version: str = ""
    resource_team: str = ""
    video_encode: str = ""
    audio_encode: str = ""
    custom_regex_match: str = ""
    # technical variables: resolution / video format / audio / source
    resolution: str = ""          # 2160p / 1080p / 720p / 480p (4K -> 2160p)
    video_format: str = ""        # WEB-DL / BluRay / Remux / UHD BluRay / HDTV ...
    video_codec: str = ""         # HEVC / AVC / AV1, maybe "HEVC 10bit"
    audio_codec: str = ""         # Atmos / TrueHD / DTS-HD / DDP / AAC ...
    audio_count: str = ""         # 2Audios / Multi
    group: str = ""               # release group / platform tag
    edition: str = ""             # source + effect edition label

    def as_vars(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data["season_episode"] = (
            "S%02dE%02d" % (self.season_num, self.episode_num)
            if self.season_num is not None and self.episode_num is not None
            else ""
        )
        data["first_letter"] = self.title[:1].upper() if self.title else ""
        if "4k" in (self.resource_pix or "").lower():
            data["resource_pix"] = "2160p"
        # compatibility aliases so templates can use either naming style
        data["resolution"] = self.resolution or data["resource_pix"]
        data["videoFormat"] = self.video_format or self.resource_type
        data["videoCodec"] = self.video_codec or self.video_encode
        data["audioCodec"] = self.audio_codec or self.audio_encode
        data["audio_count"] = self.audio_count
        data["group"] = self.group or self.resource_team or self.custom_regex_match
        data["releaseGroup"] = data["group"]
        data["source"] = self.video_format or self.resource_type
        data["effect"] = self.resource_effect
        data["edition"] = " ".join(
            x for x in (self.video_format, self.resource_effect) if x
        ) or self.edition
        return data

    @property
    def is_tv(self) -> bool:
        return self.media_type == "tv"


@dataclass
class ShareFile:
    """One file enumerated from a 115 share."""

    file_id: str
    name: str
    size: int = 0
    path: str = ""  # path inside the share
    pick_code: str = ""      # account-direct /d route
    sha1: str = ""
    share_code: str = ""     # share-direct /s route: share code
    receive_code: str = ""   # share-direct /s route: password / receive code
    # video | image | data. Old callers without this field are treated as video.
    suffix_group: str = "video"


@dataclass
class OrganizeRecord:
    id: int | None = None
    external_file_id: str = ""
    ingest_method: str = "share"  # physical | share | virtual
    status: str = STATUS_UNRECOGNIZED
    original_name: str = ""
    current_name: str = ""
    new_name: str = ""
    new_dir: str = ""
    new_season_dir: str = ""
    tmdb_id: str = ""
    media_type: str = ""
    season_number: int | None = None
    episode_number: int | None = None
    category_name: str = ""
    category_cid: str = ""
    target_cid: str = ""
    media_version_path: str = ""
    reason: str = ""
    washing_level: int | None = None
    washing_slot_id: str = ""
    source_snapshot: dict[str, Any] = field(default_factory=dict)
    result_snapshot: dict[str, Any] = field(default_factory=dict)
    strm_path: str = ""
    corrected: bool = False
    processed_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not self.processed_at:
            self.processed_at = datetime.now().isoformat(timespec="seconds")
        if not self.updated_at:
            self.updated_at = self.processed_at
