# 115share Organizer

把 **115 分享码**里的文件，用 TMDB 识别、按自定义规则重命名与多级分类后，生成可直接播放的 **strm** 的独立小项目。内置 302 播放换链、Emby 多端口反代、Telegram / Emby 通知，**全部配置都在网页里完成**，不需要手改 YAML 或敲命令。

- 镜像：`yan11xx/share115`（`latest` 与版本标签均为 `linux/amd64` + `linux/arm64` 多架构）
- 源码：<https://github.com/yan11xx/share115>
- 控制台端口：`9120`；Emby 反代从 `9121` 起

---

## ✨ 功能特性

| 功能 | 说明 |
|---|---|
| 网页操作 | 打开 `http://<服务器IP>:9120` 填配置、测试、预览/执行整理、查记录、人工纠正，无需命令行 |
| TMDB 主识别 | 以 TMDB 为准补全标题/年份/tmdb_id/类型/语种；匹配不到记为 `unrecognized`，不生成 strm |
| 多级分类 + 洗版 | 可视化编辑分类规则（电影/剧集分组、类型/地区/语言勾选）与洗版规则（分辨率/特效/来源优先级） |
| 重命名规则 | 模板 + 实时预览 + 积木变量点击插入；技术标签同时从文件名和上级文件夹提取 |
| 内置 302 播放 | `/s/` 分享直连（免 115 登录）或 `/d/` 账号直连（需扫码授权）；用播放器 UA 换 115 CDN 直链 |
| Emby 多端口反代 | 一条端口对应一个 Emby，支持 WebSocket / Range 断点续传；拦截 stream 请求换直链后 302，避免 Emby 访问 strm 地址失败返回 500 |
| 消息通知 | Telegram 汇总 + Emby 六类事件（播放开始/停止、入库、删除、认证成功/失败）；入库多集按静默窗口合并；图文海报按来源 Emby 精确取图 |
| 记录与检测 | 整理记录筛选/纠正/批量重生成、历史链接失效检测与 strm 清理、按天轮转的运行日志 |
| 控制台登录 | 账号密码保护整站，PBKDF2 加盐存库，连续 5 次错误锁定 60 秒 |

---

## 🚀 快速开始

### 准备

一台装有 Docker Engine + Compose 插件的机器，以及一个可访问的 115 分享（带提取码更佳）。镜像不含任何密钥，配置全部在网页填写或运行时挂载。

### 方式 A：docker compose（推荐，bridge 网络，通用）

```bash
mkdir -p config data/strm
cat > docker-compose.yml <<'EOF'
services:
  share-organizer:
    image: yan11xx/share115:latest
    container_name: share-organizer
    restart: unless-stopped
    ports:
      - "9120:9120"   # Web 控制台
      - "9121:9121"   # Emby 反代 1（需要多条时在网页添加并映射对应端口）
    volumes:
      - ./config:/app/config:ro
      - ./data:/app/data
      - /path/to/your/media/share:/app/data/strm   # 改成 Emby 媒体库的实际路径
EOF
docker compose up -d
```

> `/path/to/your/media/share` 必须与网页「配置」里的 `share.local_path`（默认 `./data/strm`，即容器内 `/app/data/strm`）保持一致，否则 Emby 读不到生成的 strm。

### 方式 B：docker run

```bash
mkdir -p config data/strm
docker run -d \
  --name share-organizer \
  --restart unless-stopped \
  -p 9120:9120 -p 9121:9121 \
  -v "$PWD/config:/app/config:ro" \
  -v "$PWD/data:/app/data" \
  -v "/path/to/your/media/share:/app/data/strm" \
  yan11xx/share115:latest
```

### 方式 C：host 网络（容器共享宿主机网络，无需端口映射）

容器直接使用宿主机的网络命名空间，监听的 `9120`、`9121` 等端口就是宿主机端口，无需 `-p` 映射、无需建网络、无需指定容器 IP。局域网设备直接访问 `http://<服务器IP>:9120` 即可。

```bash
mkdir -p config data/strm
docker run -d \
  --name share-organizer \
  --restart unless-stopped \
  --network host \
  -v "$PWD/config:/app/config:ro" \
  -v "$PWD/data:/app/data" \
  -v "/path/to/your/media/share:/app/data/strm" \
  yan11xx/share115:latest
```

若用 compose，把 `ports` 段替换为 `network_mode: host`：

```yaml
    network_mode: host
```

> host 模式在 Linux 服务器上原生可用（Docker Desktop for Mac/Windows 支持有限）。新增反代端口后需重启容器生效。

---

## 🔑 首次登录

首次启动会随机生成管理员密码并打印到容器日志：

```bash
docker logs share-organizer
```

用户名默认 `admin`（可用环境变量 `SHARE115_ADMIN_USER` / `SHARE115_ADMIN_PASSWORD` 预设）。登录后请到顶栏「账号设置」改成自己的账号和密码。整站所有页面与接口都需要登录。

忘记密码可在宿主机重置：

```bash
docker exec -it share-organizer python -m share_organizer.cli --set-admin-password '你的新密码'
docker exec -it share-organizer python -m share_organizer.cli --set-admin-user '你的新账号'
```

---

## ⚙️ 网页配置要点

1. **配置**：填 strm 输出根目录、302 地址（如 `http://<服务器IP>:9120`）、路由（`/s` 或 `/d`）、文件筛选。分享码可直接粘贴完整链接（`https://115.com/s/xxxx?password=yyyy`），程序自动提取分享码与提取码。媒体图片后缀、媒体数据后缀可勾选；填了后缀后，分享内同目录的图片/字幕会下载到 strm 旁边，图片保留原名，字幕/nfo 使用 strm 的文件名（参考 CMS 行为）。
2. **网络代理**：勾选后填 HTTP/HTTPS 代理，可点「测试代理」。代理只作用于 TMDB 与 Telegram 通知；**115 换链与播放始终直连，不走代理**。
3. **TMDB**：填 v3 Key 或 v4 Bearer（同时填 bearer 优先），点「测试 TMDB」。默认严格模式：TMDB 没匹配的文件不生成 strm，只留记录等待纠正。
4. **执行整理**：每行填一个分享链接 + 可选统一提取码，先「预览整理（dry-run）」看识别/命名结果，确认后「执行并生成 strm」。重复链接/文件自动拦截，可勾选强制同步重跑。洗版会与历史已生成的 strm 比较：新版本优先级更高才生成并删除旧版本，更低则标记「被洗掉」、本次不生成；同一部电影或同一集才互相竞争。
5. **115 登录**：默认 `/s/` 分享直连**无需登录**；只有把路由改成 `/d/` 账号直连时，才到「115 账号」页扫码授权（用于推算 pickcode）。

配置持久化在 `./data/share_organizer.db`，容器重启不丢；换机器时用 `./config` 和 `./data` 两个目录迁移即可。

---

## 📺 Emby 反代与播放换链

在「Emby 反代」页点「+ 添加反代端口」，每条独立设置备注名、启用、监听端口（默认从 9121 递增）、上游 Emby 地址、播放换链开关。保存后点「重启容器使配置生效」。

- 访问某个反代端口 = 直接访问对应的那台 Emby，支持 WebSocket、Range 与流式播放，不改写 PlaybackInfo。
- **播放换链（默认开）**：反代拦截 `/videos/<id>/stream`，用 api_key 向该 Emby 取 `MediaSource.Path`，解析其中的 `/d/` pickcode 或 `/s/` 分享参数，用**播放器的 User-Agent**换取 115 CDN 直链后 302 给播放器；换链全程直连，失败自动回退原样反代。
- 通知取图用的 **Emby 地址与可选 API Key 在这条反代上填**，按来源 IP / Server.Id 精确匹配对应条目，不遍历其它上游；留空则取不到图时回退纯文本。

若容器不能自助重启，按钮会提示改在宿主机执行 `docker restart share-organizer`。

---

## 🔔 消息通知

- **Telegram**：「消息通知」页填机器人 token 与用户 ID，可点测试；整理完成/失败会推送汇总。
- **机器人触发整理**：同页勾选「允许通过机器人发分享链接触发整理任务」后，直接给机器人发 115 分享链接（可粘贴整段 App 文本）即执行整理；`/preview` 开头只预览、`/force` 开头强制同步、`/start` 查看说明。只响应所填用户 ID 的私聊消息，任务完成后仍由通知推送结果。机器人需独占（不要与其它程序共用同一个 token）。
- **Emby**：同页生成带 token 的 Webhook URL（`.../api/emby/webhook?token=...`），填进 Emby Webhooks 插件，内容类型选 `application/json`。六类事件可分别勾选：播放开始/停止、媒体入库（多集合并）、媒体删除、认证成功/失败。
- 播放与入库用「大图 + 文字」的 Telegram 图文，海报从发出通知的那台 Emby 拉取；IP 后缀按私网显示 `本地局域网`、公网显示归属省市与运营商。
- 两项通知与 TMDB 共用「网络代理」配置，开启走代理、关闭直连。

---

## 🎬 strm 播放链路

| 路由 | 格式 | 是否需要 115 登录 |
|---|---|---|
| `/s/`（默认） | `/s/<分享码>_<提取码>_<文件ID>.<ext>?/<文件名>` | 否 |
| `/d/`（可选） | `/d/<pickcode>.<ext>?/<文件名>` | 是（扫码授权推算 pickcode） |

> strm 地址中 `/s` 或 `/d` **前面的主机/端口前缀由你自行填写**，本项目只负责解析后面的参数并换成 115 直链后 302，不依赖该前缀是否可达。

---

## 💾 数据持久化

| 路径 | 内容 |
|---|---|
| `./config` | 可选的分类/洗版规则 YAML；密钥不进镜像，运行时只读挂载 |
| `./data/share_organizer.db` | 网页配置、整理记录、纠错事件、历史链接 |
| `./data/share-organizer.log` | 运行日志，按天轮转保留 14 份 |
| `/app/data/strm` | 生成的 strm 文件（需挂载到 Emby 媒体库目录） |

---

## ❓ 常见问题

- **打不开页面**：bridge 模式确认 `9120` 已映射；host 模式容器直接用宿主机端口，访问 `http://<服务器IP>:9120` 即可。
- **播放报 500 / 没有兼容的流**：通常是 Emby 自己访问 strm 里的地址失败。开启对应反代的「播放换链」，让反代拦截 stream 换 115 直链。
- **提示"分享需要提取码"**：115 免登录枚举必须带提取码，请填分享密码或使用带 `?password=` 的完整链接。
- **加了反代端口不生效**：端口变化需重启容器；host 模式下容器占用宿主机端口，新增端口无需再改端口映射。
- **TMDB 匹配不到**：检查 Key 与网络/代理，或降低严格模式、用 `words_replace` 写别名；仍未匹配会记为 `unrecognized` 等待人工纠正。

---

## 🔗 相关链接

- GitHub 源码：<https://github.com/yan11xx/share115>
- Docker Hub：<https://hub.docker.com/r/yan11xx/share115>
