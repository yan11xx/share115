# 115share Organizer

把 115 分享码里的文件**整理后按新路径/新名字生成 strm** 的独立小项目。

- **Docker 部署，网页操作**：打开 `http://<服务器>:9120`，在页面上填写配置、测试 TMDB、预览/执行整理、查看记录和人工纠正，不需要手改 YAML 或敲命令。
- **以 TMDB API 为识别主路径**：文件名只提供线索，身份和元数据（`title / year / tmdb_id / genre_ids / origin_country / original_language`）以 TMDB 为准；匹配不到就记为 `unrecognized`，不生成 strm。
- **Emby 多端口反代**（可选）：支持**同时反代多个 Emby**——每条配置一个监听端口和一个上游地址，互不干扰；支持 WebSocket、Range 断点续传与流式播放。每条可开启**播放换链**（默认开）：反代拦截 `/videos/<id>/stream` 请求，用 api_key 向该 Emby 取 `MediaSource.Path`，解析其中的 `/d/` pickcode（或 `/s/` 分享参数），用**播放器的 User-Agent**换取 115 CDN 直链后 302 给播放器，避免 Emby 自身去访问 strm 里可能无法连通的地址而返回 500；换链全程直连、不走代理，失败自动回退原样反代。在独立的「Emby 反代」标签页增删条目（备注名/启用/端口/上游/播放换链），保存后点 **重启容器使配置生效**（页面自动等待恢复）。当前 ipvlan 部署容器直接持有 `192.0.2.10`，**无需端口映射**，示例两条为 `http://服务器IP:9121` 与 `http://服务器IP:9122`（当前都指向 `http://Emby地址:8096`，可在页面改成各自的 Emby）。也可命令行 `--emby-proxy --emby-proxy-port 9121 --emby-upstream http://...`（影响第一条）。
- **302 播放完全内置**：默认 **`/s/` 分享直连**（`/s/<分享码>_<提取码>_<文件ID>.<ext>?/<文件名>`），服务端用 115 登录态调用 `share_download_url(app=chrome)` 直接拿到 115 CDN 直链并返回 302；可选 `/d/` 账号直连（`/d/<pickcode>.<ext>?/<文件名>`）。播放器请求不需要控制台登录，但服务端必须配置有效的 115 Cookie。

- docker hub 地址：https://hub.docker.com/repositories/yan11xx
