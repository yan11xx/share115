"""Command line entry point."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .config import AppConfig, load_config
from .db import RecordStore
from .models import OrganizeRecord, ShareFile
from .organizer import Organizer
from .share_source import JsonShareSource, P115ShareSource
from .strm import build_strm_path, write_strm
from .tmdb import TmdbClient
from .web import serve


def load_files(config, share_file: str | None, code: str | None, password: str | None) -> list[ShareFile]:
    if share_file:
        return JsonShareSource(config.share, share_file).enumerate()
    if code:
        config.share.code = code
    if password is not None:
        config.share.password = password
    return P115ShareSource(config.share).enumerate()


def regenerate(config, store: RecordStore, rec: OrganizeRecord):
    from .models import MediaInfo
    info = MediaInfo(
        title=rec.new_name.split(".")[0] if rec.new_name else rec.original_name,
        year="", tmdb_id=rec.tmdb_id, media_type=rec.media_type,
        season_num=rec.season_number, episode_num=rec.episode_number,
    )
    target = rec.strm_path or build_strm_path(
        config.share.local_path, info, rec.new_name or rec.original_name, rec.category_name
    )
    file = ShareFile(
        file_id=rec.external_file_id, name=rec.new_name or rec.original_name,
        path=rec.new_dir, pick_code=(rec.source_snapshot or {}).get("pick_code", ""),
    )
    return write_strm(
        config.share, file, info, target, category_name=rec.category_name,
        dry_run=config.dry_run,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="115share-organizer", description="115share Organizer：整理115分享文件并按整理后路径生成strm")
    parser.add_argument("--config", default="./config/config.yaml", help="主配置文件")
    parser.add_argument("--share-file", help="分享文件清单 JSON（离线/测试用）")
    parser.add_argument("--code", help="115 分享码（覆盖配置）")
    parser.add_argument("--password", help="115 分享密码（覆盖配置）")
    parser.add_argument("--apply", action="store_true", help="真正写入 strm 文件（默认 dry-run）")
    parser.add_argument("--plan-only", action="store_true", help="只输出整理计划 JSON")
    parser.add_argument("--check-tmdb", action="store_true", help="检查 TMDB 连通性与凭证（不整理文件）")
    parser.add_argument("--serve", action="store_true", help="启动记录查询/人工纠正 API 服务")
    parser.add_argument("--set-admin-password", help="重置控制台管理员密码（本地执行）")
    parser.add_argument("--set-admin-user", help="修改控制台管理员账号（本地执行）")
    parser.add_argument("--admin-user", help="旧参数，等同 --set-admin-user")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9120)
    parser.add_argument("--emby-proxy", action="store_true", help="启用 Emby 纯端口反代")
    parser.add_argument("--emby-proxy-port", type=int, help="反代监听端口（默认 9121）")
    parser.add_argument("--emby-upstream", help="反代上游 Emby 地址")
    args = parser.parse_args(argv)

    if os.path.exists(args.config):
        config = load_config(args.config)
    else:
        # fresh web deployment: no YAML needed, everything is filled in the page
        config = AppConfig()
        if not args.serve:
            print("提示：配置文件不存在，使用内置默认配置（可在网页保存配置）", file=sys.stderr)
    if args.apply:
        if not (config.share.cookie or "").strip():
            print(
                "错误：115 账号未登录，拒绝生成 strm。请先在网页「115 账号」页扫码授权，"
                "或在配置里填写 share.cookie。本项目只生成可播放的 strm。",
                file=sys.stderr,
            )
            return 2
        config.dry_run = False

    if args.check_tmdb:
        result = TmdbClient(config.recognize).check()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1

    if config.recognize.mode == "tmdb" and config.recognize.tmdb_require:
        rec = config.recognize
        if not (rec.tmdb_api_key or rec.tmdb_bearer_token):
            print(
                "警告：未配置 TMDB 凭证，识别将全部失败且不会生成 strm。"
                "请填写 recognize.tmdb_api_key 或 recognize.tmdb_bearer_token。",
                file=sys.stderr,
            )
    os.makedirs(os.path.dirname(config.db_path) or ".", exist_ok=True)
    store = RecordStore(config.db_path)

    admin_user = args.set_admin_user or args.admin_user
    if args.set_admin_password or admin_user:
        from .auth import AuthManager
        auth = AuthManager(config.db_path)
        if args.set_admin_password:
            auth.reset_password(args.set_admin_password)
        if admin_user:
            if not auth.reset_username(admin_user):
                print("错误：账号不能为空且不超过 64 个字符", file=sys.stderr)
                auth.close()
                return 2
        print("控制台管理员信息已更新，可用用户名：%s" % auth.username)
        auth.close()
        if not args.serve:
            return 0

    if args.emby_proxy or args.emby_proxy_port is not None or args.emby_upstream:
        from .config import EmbyProxyConfig
        if args.emby_proxy:
            config.emby_proxy.enabled = True
        if args.emby_proxy_port is not None:
            config.emby_proxy.port = args.emby_proxy_port
        if args.emby_upstream:
            config.emby_proxy.upstream = args.emby_upstream
        # keep the list view (used by the server) in sync with the CLI flags
        first = EmbyProxyConfig(
            name=config.emby_proxy.name,
            enabled=config.emby_proxy.enabled,
            port=config.emby_proxy.port,
            upstream=config.emby_proxy.upstream,
        )
        if config.emby_proxies:
            config.emby_proxies[0] = first
        else:
            config.emby_proxies = [first]

    if args.serve:
        serve(store, config, args.host, args.port)
        return 0

    files = load_files(config, args.share_file, args.code, args.password)
    organizer = Organizer(config, store)
    if args.plan_only:
        print(organizer.plan_json(files))
        return 0

    report = organizer.run(files)
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
