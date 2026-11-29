# 115share Organizer

把 115 分享码里的文件**整理后按新路径/新名字生成 strm** 的独立小项目。

- **Docker 部署，网页操作**：打开 `http://<服务器>:9120`，在页面上填写配置、测试 TMDB、预览/执行整理、查看记录和人工纠正，不需要手改 YAML 或敲命令。
- **以 TMDB API 为识别主路径**：文件名只提供线索，身份和元数据（`title / year / tmdb_id / genre_ids / origin_country / original_language`）以 TMDB 为准；匹配不到就记为 `unrecognized`，不生成 strm。
- **Emby 多端口反代**（可选）：支持**同时反代多个 Emby**——每条配置一个监听端口和一个上游地址，互不干扰；支持 WebSocket、Range 断点续传与流式播放。每条可开启**播放换链**（默认开）：反代拦截 `/videos/<id>/stream` 请求，用 api_key 向该 Emby 取 `MediaSource.Path`，解析其中的 `/d/` pickcode（或 `/s/` 分享参数），用**播放器的 User-Agent**换取 115 CDN 直链后 302 给播放器，避免 Emby 自身去访问 strm 里可能无法连通的地址而返回 500；换链全程直连、不走代理，失败自动回退原样反代。在独立的「Emby 反代」标签页增删条目（备注名/启用/端口/上游/播放换链），保存后点 **重启容器使配置生效**（页面自动等待恢复）。当前 ipvlan 部署容器直接持有 `192.0.2.10`，**无需端口映射**，示例两条为 `http://服务器IP:9121` 与 `http://服务器IP:9122`（当前都指向 `http://Emby地址:8096`，可在页面改成各自的 Emby）。也可命令行 `--emby-proxy --emby-proxy-port 9121 --emby-upstream http://...`（影响第一条）。
- **302 播放完全内置**：默认 **`/s/` 分享直连**（`/s/<分享码>_<提取码>_<文件ID>.<ext>?/<文件名>`），服务端用 115 登录态调用 `share_download_url(app=chrome)` 直接拿到 115 CDN 直链并返回 302；可选 `/d/` 账号直连（`/d/<pickcode>.<ext>?/<文件名>`）。播放器请求不需要控制台登录，但服务端必须配置有效的 115 Cookie。

## 快速开始（Docker + 网页）

### 一键脚本（推荐）

仓库根目录已备好脚本，会依次完成：检查 Docker → 创建 `config/`、`data/strm` 目录 → 缺失时从 `.example` 生成配置 → 构建镜像 → 启动容器 → 等待服务就绪并打印访问地址。

```bash
# Linux / Mac / 服务器 / Windows Git Bash
chmod +x deploy.sh
./deploy.sh              # 一键构建 + 启动
./deploy.sh --no-cache   # 无缓存重建（改了依赖时用）
./deploy.sh --logs       # 启动后跟随日志
./deploy.sh --stop       # 停止容器（数据保留）

# Windows 本机（双击或命令行）
deploy.bat
```

### 手动命令

```bash
# 1. 启动容器（默认就是 Web 控制台）
docker compose up -d --build
```

然后浏览器打开 **http://<服务器IP>:9120**，先登录控制台：

0. 首次启动会随机生成管理员密码并打印到容器日志（`docker logs share-organizer`），用户名默认 `admin`（可改，不限于 admin）；也可以用环境变量 `SHARE115_ADMIN_USER` / `SHARE115_ADMIN_PASSWORD` 预设初始账号密码。登录后请在顶栏「账号设置」里改成自己的账号和密码。控制台保存着 115 登录态与 TMDB 凭证，未登录无法访问任何页面或接口。
1. 在「配置」区填写全部配置，点 **保存配置**（存进 SQLite，不是写文件）：
   - **115 分享与 strm**：分享码/密码、strm 输出目录（整理后路径的根）、302 地址、最小体积、后缀等。
     - 「分享码」可填**纯分享码**，也可直接粘贴**完整分享链接**（如 `https://115.com/s/xxxxx?password=yyyy`），程序会自动解析出分享码和提取码。
     - 115 免登录枚举需要**提取码**：请填「分享密码 / 接收码」，或使用带 `?password=` 的完整链接。没有提取码的分享会报「分享需要提取码」，这是 115 接口限制，不是配置错误。
   - **网络代理**：勾选启用后填 HTTP/HTTPS 代理（如 `http://代理地址:端口`）和 no_proxy；**部署已不预置代理环境变量或 YAML 代理段**，关闭即直连，代理完全由页面填写。可点 **测试代理** 验证连通性。作用于 TMDB 请求与 Telegram 通知；115 换链与播放始终直连。
   - **消息通知**（独立标签页）：填写 Telegram 机器人 token 与用户 ID，开启后「执行整理」完成或失败会推送汇总；同页可开启 **Emby 通知**，把页面生成的 Webhook URL 填进 Emby 的 Webhooks 插件（内容类型 `application/json`，按需勾选事件）。支持开始播放 `playback.start`、停止播放 `playback.stop`、媒体入库 `library.new`（兼容旧版 `item.added`）、媒体删除 `library.deleted`、用户认证成功 `user.authenticated`、用户认证失败 `user.authenticationfailed` 六类事件，可分别勾选；同一部剧的连续多集入库会在可配置的静默窗口结束后合并为一条通知。播放（开始/停止）与入库采用「大图 + 文字」的 Telegram 图文消息，海报从发出通知的那台 Emby 拉取：地址与可选 API Key 在「Emby 反代」页逐条配置，按来源/Server.Id 精确匹配对应反代，不再有全局填项；取不到海报时自动回退为文字消息。通知中的 IP 地址按来源显示后缀：私网/回环/保留地址显示 `本地局域网`，公网 IP 显示其归属省市与运营商（如 `江苏省南京市 电信`），查询结果进程内缓存，接口不可用时只显示 IP。两项通知都先点测试按钮验证；与 TMDB 共用「网络代理」页配置，开启代理后走代理，关闭则直连。
   - **Emby 反代**（独立标签页）：可点「+ 添加反代端口」增加任意多条，每条独立设置备注名、启用开关、监听端口（新增默认从 9121 递增）、上游 Emby 地址和播放换链开关，也可删除；保存后点 **重启容器使配置生效**，期间页面会短暂中断并自动刷新。若容器未设置 `restart: unless-stopped` 且未挂载 docker.sock，按钮会提示改在宿主机执行 `docker restart share-organizer`。
   - **TMDB 识别**：API 域名（可改反代地址）、v3 Key / v4 Bearer、语言、严格模式、识别词替换。
   - **重命名规则**：可视化编辑——模板输入框旁有实时预览，「积木变量」点击即可插入，另有简洁/完整预设。
   - **智能分类规则**：独立标签页；按电影/剧集分组，规则列表可排序，名称/目标目录表单化；类型、国家地区、语言条件点开下拉框勾选（收起时只显示已选值），标题包含可手填，自动生成 category.yaml。
   - **洗版规则**：表单化编辑——先选冲突模式（洗版/共存/跳过）和选优范围，再用策略组 + 优先级阶梯设置分辨率/编码/来源/特效等条件，自动生成 tidy.yaml；高级区仍可直接编辑 YAML 原文。
2. 默认 `/s/` 分享直连**无需 115 登录**：只要分享链接带 `?password=`（或单独填了提取码），即可生成可播放 strm。只有把「302 路由」改成 `/d/` 账号直连时，才需要到「115 账号」页**扫码登录授权**（或粘贴 Cookie）来推算 pick_code；此时扫码前可在「扫码客户端」下拉框选择与手机一致的客户端，未登录会拦截写 strm（预览不受限）。
3. 点 **测试 TMDB**（及 **测试代理**），确认凭证和网络正常。
3. 点 **预览整理（dry-run）**，在任务日志里看识别/命名结果；确认后点 **执行并生成 strm**。
4. 在「同步与整理记录」里按状态筛选、人工纠正；纠正后会自动按命名规则生成新文件名和 strm，并记入事件流水。
5. 想先用离线样例试，在「执行整理」的文件清单 JSON 框里填 `/app/tests/share_files.json`（该路径仅在把 tests 挂进容器时存在；正式部署留空即从分享码枚举）。

配置在一台机器上保存后会持久化到 `./data/share_organizer.db`，容器重启不丢；页面上的表单每次打开都会从数据库回读。

运行日志写入 `./data/share-organizer.log`，每日轮转并保留 14 份（`share-organizer.log.YYYY-MM-DD`），同样位于挂载的数据目录；右上角「运行日志」入口可直接筛选/下载，`docker logs` 也会同步输出。

## 网页功能

| 区域 | 能做什么 |
|---|---|
| 控制台账号 | 账号密码登录保护整站；顶栏显示当前账号，可在「账号设置」里修改账号（不限 admin）和密码、退出登录；密码 PBKDF2 加盐哈希存库，会话为 HttpOnly Cookie，连续 5 次密码错误锁定 60 秒 |
| 115 账号 | 可选扫码客户端（115 App / 微信小程序 / 支付宝小程序 / 网页端等）扫码登录授权，或粘贴 Cookie；登录态检测；仅 `/d/` 账号直连需要（用于推算 pick_code），默认 `/s/` 分享直连无需登录 |
| 配置 | strm 目录、strm 地址与路由（本项目内置 302 服务，如 `http://服务器IP:9120`、路由 `/s` 分享直连或 `/d` 账号直连）、文件筛选、TMDB 凭证与严格模式、识别词替换；保存即生效。分享链接与提取码只在「执行整理」中填写，不再重复保存 |
| 重命名规则 | 模板 + 实时预览 + 积木变量点击插入 + 预设 |
| 智能分类规则 | 独立标签页；电影/剧集分组、规则可排序；类型/国家地区/语言点开下拉勾选、收起显示已选值，标题包含自由填写，自动生成 category.yaml；保存时拦截非法取值 |
| 洗版规则 | 冲突模式/选优范围单选，策略组与优先级阶梯表单化编辑；分辨率、特效、来源从固定选项勾选（可多选 + 排除），发布组等自由字段仍可手填；保存时拦截非法取值，自动生成 tidy.yaml |
| Emby 反代 | 独立标签页增删多条端口反代（备注名/启用/端口/上游/播放换链），一条端口对应一个 Emby；拦截 stream 请求换 115 直链后 302，避免 Emby 访问 strm 地址失败导致 500；保存后一键重启容器，自动轮询等待服务恢复，完全内置 |
| TMDB | 一键连通性检查，返回样例匹配结果 |
| 执行整理 | 每行一条批量填写分享链接/分享码 + 可选统一提取码，或填 JSON 清单路径；预览（dry-run）或执行；重复链接/文件自动拦截，可勾选强制同步重跑；后台线程运行，实时日志与状态轮询 |
| 整理记录 | 状态统计、按状态/类型/分类筛选、单条/批量纠正、单条/批量删除记录、自动重命名并生成 strm、查看事件流水；支持批量/全部重生成——按当前重命名与分类规则重新生成选中或全部历史记录的 strm，目标目录变化时自动删除旧路径文件并清理空目录 |
| 历史链接 | 按链接逐条记录结果；支持一键检测全部、仅检测未检测、按检测状态筛选、多选/一键删除已失效链接；明确失效或删除链接时自动清理关联 strm 及残留空目录，提取码/网络问题不删 |
| 消息通知 | Telegram 机器人配置（启用 / token / 用户 ID），保存、重置与发送测试消息；执行整理完成或失败时推送汇总。Emby 通知：自动生成带 token 的 Webhook URL，供 Emby Webhooks 插件调用；六类事件（播放开始/停止、入库、删除、认证成功/失败）可分别勾选，入库多集剧按静默窗口合并推送；与 TMDB 共用代理配置，115 换链/播放仍直连不受影响 |
| 运行日志 | 已移到右上角入口；持久化记录启动、配置/规则变更、整理任务、纠正/删除、分享检测与清理；页面按级别/关键字筛选、自动刷新、下载；文件按天轮转保留 14 天 |

默认严格模式 `recognize.tmdb_require: true`：TMDB 没匹配的文件不会生成 strm，只留记录等待人工纠正。

**115 登录门禁（仅 `/d/`）**：本项目定位是生成**能播放**的 strm，不生成无用文件。默认的 `/s/` 分享直连只需「分享码_提取码_文件ID」三段齐全，无需登录、无需 pick_code。若改用 `/d/` 账号直连，则所有会写 strm 的入口（执行整理、批量/全部重生成、纠正后重生成）都要求 115 已授权且登录态有效；未登录或 Cookie 失效时请求直接返回 403。CLI 使用 `--apply` 且路由为 `/d/` 时同样检查 Cookie 配置。预览整理只读不写，无需登录。

**控制台登录门禁**（账号密码）：所有页面与 API 都要先登录控制台，未登录访问首页会跳转登录页，接口返回 401。密码以 PBKDF2-HMAC-SHA256 + 随机盐存进 SQLite，不明文保存；登录成功后下发 HttpOnly / SameSite=Lax 会话 Cookie，服务重启即失效；同一来源连续 5 次密码错误会锁定 60 秒。忘记密码可在宿主机重置：

```bash
docker exec -it share-organizer python -m share_organizer.cli --set-admin-password '你的新密码'
# 只改账号（或和 --set-admin-password 一起用）
docker exec -it share-organizer python -m share_organizer.cli --set-admin-user '你的新账号'
```

## 镜像构建与 Docker 启动

在项目根目录（含 `Dockerfile` 和 `docker-compose.yml`）执行。所有命令都在宿主机上跑。

### 方式一：docker compose（推荐，ipvlan 网络）

```bash
# 进入项目目录
cd share-organizer

# 首次部署先创建外部 ipvlan 网络（已存在则跳过）
docker network create -d ipvlan -o parent=eth0 -o ipvlan_mode=l2 \
  --subnet 192.0.2.0/24 --gateway 192.0.2.1 ipvlan_net

# 构建镜像 + 后台启动（镜像不存在或代码更新后都会重新构建）
docker compose up -d --build

# 之后每次只改代码想重建，用这条即可
docker compose up -d --build

# 查看运行状态 / 实时日志
docker compose ps
docker compose logs -f share-organizer

# 停止 / 重启（数据保留在 ./data，不会丢）
docker compose stop
docker compose restart
docker compose down
```

`docker-compose.yml` 里的关键配置：

```yaml
build: .                                   # 用当前目录 Dockerfile 构建镜像
networks:
  ipvlan_net:
    ipv4_address: 192.0.2.10           # 容器直接持有该 IP，无需端口映射
command: ["--config", "/app/config/config.yaml", "--serve"]
volumes:
  - ./config:/app/config:ro                # category.yaml / tidy.yaml；config.yaml 含密钥，不进镜像
  - ./data:/app/data                       # SQLite 记录 + 网页配置 + TMDB 缓存（WORKDIR=/app）
  - /vol1/1000/video/share:/app/data/strm  # Emby 读取的 strm 目录，按实际路径改
```

部署后从局域网其它设备访问 **http://服务器IP:9120**，Emby 反代为 **http://服务器IP:9121**。ipvlan L2 的限制：宿主机自身 ping/curl 不到容器 IP，请从同网段其它机器验证。代理不在 YAML 或环境变量里，请在网页「网络代理」页填写。

如果曾用 `docker cp` 直接热修过容器里的代码，先固化再重建，否则改动会被 `up -d --build` 覆盖：

```bash
docker commit share-organizer share115-organizer:latest   # 把当前容器状态写成镜像
docker tag share115-organizer:latest share115-organizer:$(date +%Y%m%d)  # 留一份可回滚标签
# 之后按原挂载/端口/环境变量 docker run（或 docker compose up -d --force-recreate）即可
```

挂载目录不会进入镜像，SQLite 记录和 strm 文件不会丢。

### 方式二：纯 docker build + docker run（不用 compose）

```bash
# 1. 构建镜像（标签可自行修改）
docker build -t share-organizer:latest .

# 2. 建好宿主机目录（挂载前先创建，避免被 docker 创建成 root 所有）
mkdir -p ./config ./data/strm

# 3. 启动容器（默认就是 Web 控制台，ENTRYPOINT 已带 --serve）
docker run -d \
  --name share-organizer \
  --restart unless-stopped \
  --network ipvlan_net --ip 192.0.2.10 \
  -v "$PWD/config:/app/config:ro" \
  -v "$PWD/data:/app/data" \
  -v "/vol1/1000/video/share:/app/data/strm" \
  share-organizer:latest

# 查看日志 / 状态
docker logs -f share-organizer
docker ps --filter name=share-organizer

# 停止 / 删除 / 重启（删除不会动 ./data 里的数据）
docker stop share-organizer
docker rm share-organizer
docker restart share-organizer
```

> 上面的 `-v "/vol1/1000/video/share:/app/data/strm"` 是 Emby 媒体库路径，按你的实际目录改；它必须与网页「配置」里的 `share.local_path`（默认 `./data/strm`，即容器内 `/app/data/strm`）一致。

### 说明与排错

- 容器入口 `python -m share_organizer.cli`，镜像默认 `CMD` 带 `--serve`，**启动即 Web 控制台**（ipvlan IP 的 9120 端口），当前部署打开 `http://服务器IP:9120` 即可。
- `.dockerignore` 排除 `config/config.yaml`、`category.yaml`、`tidy.yaml`，TMDB key 和分享密码不会被打进镜像，只在运行时通过只读卷挂载提供。
- 即使不挂载任何配置文件也能启动：没有 YAML 时容器用内置默认配置，全部在网页里填。
- strm 内容指向 `share.strm_base_url`，本项目不实现 302。默认 `/s/` 分享直连格式为 `/s/<分享码>_<提取码>_<文件ID>.<ext>?/<url编码文件名>`，三段缺一不可（缺失时拒绝写入坏链接），无需登录；可选 `/d/` 账号直连格式 `/d/<pickcode>.<ext>?/<url编码文件名>`，pickcode 由登录态推算。
- 定时整理：在宿主机 cron 里调 Web API 即可，例如
  `curl -X POST http://127.0.0.1:9120/api/organize -H 'Content-Type: application/json' -d '{"apply":true}'`。
- 本机没有 Docker 时先安装 Docker Engine + Compose 插件，再用 `docker version` 和 `docker compose version` 确认可用。

## 推送镜像到 Docker Hub

镜像里不含任何密钥（`config.yaml` 被 `.dockerignore` 排除），推送是安全的；配置全部靠运行时挂载或网页填写。

### 准备

1. 在 <https://hub.docker.com> 确认账号 `yan11xx` 下有一个名为 `share115` 的仓库（Public 或 Private；没有就点 Create Repository 建一个）。
2. 本机登录。建议用 **Access Token** 代替密码（Hub → Account Settings → Security → New Access Token）：

```bash
docker login
# 用户名填 yan11xx，密码处粘贴 Access Token
```

### 一键推送脚本

脚本和 compose 已预置默认用户名 `yan11xx`，不用每次传参：

```bash
# Linux / Mac / Git Bash
chmod +x push.sh
./push.sh                  # 推 yan11xx/share115:latest
./push.sh v1.0.0           # 同时推 v1.0.0 和 latest
./push.sh --login          # 先登录再推
./push.sh --no-cache       # 无缓存重建

# Windows 本机
push.bat
```

如果要换账号/改镜像名，可传参数（第一个参数是用户名、第二个是标签），或用环境变量 `DOCKERHUB_USERNAME` / `DOCKERHUB_IMAGE` / `DOCKERHUB_TAG` 覆盖。

脚本做的事：构建 → 打 tag（非 latest 标签会额外打一个 `latest`）→ `docker push`。推送失败时会提示登录或先建仓库。

### 等价手动命令

```bash
docker build -t yan11xx/share115:latest .
docker push yan11xx/share115:latest
```

### 服务器从 Hub 拉取部署

用随仓库附带的 `docker-compose.hub.yml`（已预置 `yan11xx`，只拉镜像、不本地构建）：

```bash
# 在服务器上，先建好目录
mkdir -p config data/strm

# 拉取并启动（镜像不存在会自动 pull；更新镜像时加 --pull always）
docker compose -f docker-compose.hub.yml up -d --pull always
```

之后打开 `http://<服务器IP>:9120` 填配置即可。若 Hub 仓库是私有，服务器需先 `docker login`。

> 服务器上的 `./config` 和 `./data` 仍是本地目录：容器不携带配置和记录，换机器时用这两个目录迁移即可。

## 命令行（可选）

网页是主要入口，CLI 仍可用于脚本/调试：

```bash
python -m share_organizer.cli --config config/config.yaml --check-tmdb
python -m share_organizer.cli --config config/config.yaml --share-file tests/share_files.json --plan-only
python -m share_organizer.cli --config config/config.yaml --code <码> --password <密码> --apply
python -m share_organizer.cli --config config/config.yaml --serve   # 本地起 Web 控制台
```

注意：CLI 用 YAML 配置，网页用数据库配置；首次启动网页会把 YAML 里的值导入数据库作为初始默认值，之后以网页保存的配置为准。

## TMDB 识别（主路径）

1. 文件名解析只提供线索：候选标题、年份、电影/剧集、季集号、分辨率/编码/小组等资源标签；`words_replace` 可把 `Iron Man => tmdb=1726` 这类别名写成显式 ID。
2. 文件名匹配不到时，自动回退到视频的**上级文件夹名**继续识别：优先用文件夹里的 `tmdb=ID`，否则用剧集名+年份搜索；`4K / 1080P / DV / 原盘 / REMUX / HDR` 等画质标签会被过滤，`Season 01` 这类纯季目录会自动跳过并继续向上找剧名目录。文件名里的季集与画质信息仍然保留，不受回退影响。
3. 有显式 `tmdb=xxx` 时直接取详情；否则按标题+年份+类型对 TMDB 搜索结果打分，选中候选后再拉详情。
4. 详情补全规范标题、年份、`tmdb_id`、`genre_ids`、`origin_country`、`original_language`，供 `category.yaml` 分类、命名规则和洗版判重使用。
5. **TMDB 没有任何匹配 → `unrecognized`，不生成 strm**，记录里写明原因，等人工纠正。

凭证支持 v3 `tmdb_api_key` 和 v4 `tmdb_bearer_token`（同时填写时 bearer 优先），申请地址：<https://www.themoviedb.org/settings/api>。本地 `config/config.yaml` 已预置可用的 TMDB key。

- `recognize.tmdb_cache_path`：磁盘缓存，连负结果（搜不到）也缓存；`tmdb_retries` 对 429/5xx 退避重试。
- `mode: moviepilot` 可切回 MoviePilot 识别；`mode: none` 仅用于离线测试。

## 重复拦截与洗版

- **链接级**：同一分享链接只要曾真正生成过 strm（`share_sync_history.strm_created > 0`），再次提交会被拦截，历史里记一条「重复跳过」，不再枚举/识别/写 strm。
- **文件级**：按 115 `file_id` 判断，已成功生成过 strm 的文件在后续任务中标为「已淘汰 · 重复文件」，避免同一资源从别的链接重复入库。`dry-run` 预览不会把文件标记成已同步，失败/待纠正的链接也允许重试。
- **强制同步**：「分享同步」页勾选「强制重新同步」后，两层拦截都会跳过，重新识别并按 `tidy.yaml` 在同批次内洗版、覆盖生成新 strm，用于主动换版本。
- 同一批粘贴的重复链接会自动去重，只处理一次。

### 画质 / 特效参数受控

`priority_level` 条件只使用标准字段：`resolution`（分辨率）、`effect`（特效）、`videoFormat`（来源），看图勾选即可，可多选，并可勾选「排除」生成 `!DV` 这类排除规则：

- 分辨率：`2160p`（即 4K）/ `1080p / 720p / 480p`
- 特效：`DV / HDR / HDR10 / HDR10+ / HDR DV / HDR10 DV / HDR10+ DV`
- 来源：`Remux / UHD BluRay / UHD / BluRay / WEB-DL / WEBRip / HDTV / DVDRip`

`videoCodec`、`audioCodec`、`releaseGroup` 等字段取值空间是开放的，仍保留手动输入。即使绕过页面直接提交 `/api/rules` 或 `/api/config`，后端也会校验上述字段，非法取值返回 400 且不落盘，避免乱填后规则永远匹配不上。

## 命名规则

规则语法：`{变量}` 取值，`<...>` 块内变量非空才拼接，支持 `.replace(' ', '.')` 和 `{season_num:02d}`。

变量：`title / year / tmdb_id / season_num / episode_num / season_episode / first_letter / fps / custom_regex_match`。

**技术变量**：`resolution`（2160p/1080p，4K 自动转 2160p）、`videoCodec`（HEVC/AVC/AV1，含 10bit）、`videoFormat`（WEB-DL/BluRay/Remux/UHD BluRay/HDTV）、`audioCodec`（Atmos/TrueHD/DTS-HD/DDP/AAC + 5.1）、`audio_count`（音轨数）、`effect`（HDR10/DV，可 `.replace(' ', '.')`）、`releaseGroup`/`group`（发布组/平台如 NF、Baha）、`edition`（来源+特效）。

这些技术标签**同时从文件名和上级文件夹名提取**（115 分享里常见 `S01E02.mkv` 这种裸文件名，画质标签全在文件夹上），只有文件名没写时才用文件夹的值补齐。默认规则示例：

```
{title}.{year}<.{resolution}><.{videoCodec.replace(' ', '.')}><.{videoFormat}><.{audioCodec.replace(' ', '.')}><.{effect.replace(' ', '.')}><.{releaseGroup}>
```

## HTTP API

网页本身就是这些 API 的前端，也可直接调用：

```
GET  /api/config                   GET/POST /api/config   保存网页配置
POST /api/tmdb/check               检查 TMDB
POST /api/organize                 启动任务 {apply, json_path, links, password, force}
GET  /api/organize/<job_id>        任务状态 + 日志 + 报告
GET  /api/stats  /api/records  /api/records/<id>/events
POST /api/records/<id>/correct    POST /api/records/batch-correct
POST /api/records/batch-regenerate  {ids:[...]} 或 {all:true}（按当前规则重生成 strm）
POST /api/records/<id>/delete     POST /api/records/batch-delete  {ids:[...]}
GET  /api/sync/history            POST /api/sync/history/<id>/check
POST /api/sync/history/check-all  GET  /api/sync/check/<check_id>
POST /api/sync/history/batch-delete  {ids:[...]}
POST /api/sync/history/<id>       删除单条链接（同时清理关联 strm）
GET  /api/logs?level=&keyword=&limit=  查询持久化日志
GET  /api/logs/download           下载完整日志文件
```

「批量重生成」按当前「重命名规则 / 智能分类规则」重新调用 TMDB 识别、命名与分类，重新生成选中或全部历史记录的 strm；若新路径与旧路径不同，会删除旧路径的 strm 并向上清理变空的目录（仅限配置的 strm 目录内）。这样修改分类目标目录（如改成 `电视剧/国产剧` 多级目录）后，无需重新同步分享即可让历史记录落到新目录。

删除记录只删 SQLite 里的整理记录和关联事件，**不会删除网盘文件或 strm 文件**；删除后该资源不再被重复拦截，可重新同步生成。

历史链接的「检测」会先免登录枚举该分享，再用枚举到的文件直接调用 115 分享下载接口（`share_download_url(app=chrome)`，与内置 302 播放完全同源）做**下载链路验证**：115 枚举接口在分享过期后仍会返回完整文件列表，因此「枚举成功」不能证明有效；该接口对有效分享返回 CDN 直链，对过期分享明确报 `errno=4100018 链接已过期`，此时判为失效并删除该链接生成的 strm。需要登录、需要提取码、网络错误一律记为「无法确认」，不会删任何文件。也支持 API 明确返回「分享不存在 / 已删除 / 已失效」（仅限配置的 strm 目录内），同时把对应记录标为 `unqualified`、清空 `strm_path` 并写入 `share_expired` 事件，因此该资源之后可以重新同步。提示「需要提取码」或网络异常时不会删除任何文件。「一键检测」按链接去重后在后台执行，页面实时显示进度与各类结果；勾选「仅检测未检测」可跳过已有结果的链接。历史表支持按检测状态筛选、多选删除以及一键删除全部已失效链接；删除分享链接时会先清理该链接生成的所有 strm（只删配置目录内实际存在的文件），并向上删除因此变空的目录（遇到非空目录即停止，strm 根目录永不删除），再更新关联整理记录并移除历史行。

`status` 取值：`success / unrecognized / unqualified / failed`。

## 代码结构

```
share_organizer/
  tmdb.py         TMDB 客户端：搜索打分 / 详情补全 / 缓存 / 重试
  recognizer.py   文件名线索 + TMDB 主识别
  naming.py / classifier.py / washing.py / organizer.py
  share_source.py 115 分享枚举（p115client）或 JSON 清单
  share_check.py  分享有效性判定 + 失效时安全清理生成的 strm
  strm.py         按整理后路径生成 strm
  db.py           整理记录 + 纠错事件（SQLite，线程安全）
  settings.py     网页配置持久化（SQLite app_settings）
  web.py          Web 控制台 + HTTP API + 后台任务
  static/index.html  单页控制台（零外部依赖）
  cli.py          命令行入口
```

## 规则与字段说明

| 项目 | 说明 |
|---|---|
| 分类策略 | `category.yaml` |
| 洗版策略 | `tidy.yaml` |
| 命名规则 | 可视化编辑生成 |
| 302 strm | 默认 `/s/<分享码>_<提取码>_<文件ID>` 分享直连（免登录）；可选 `/d/<pickcode>` 账号直连（需 115 登录授权） |
| 整理记录 | SQLite 整理记录 |
| 纠错 | 事件流水 |

## 测试

```bash
python -m unittest discover -s tests -v
```

243 个测试：`test_emby_proxy` 验证多条反代配置往返、旧单条配置迁移、重启后按数据库里保存的每条上游地址分别启动监听（而非 YAML 初始值）、stream 请求拦截 302 与 UA 传递、失败回退、播放换链开关持久化，`test_playback` 验证 /d/ pickcode 与 /s/ 分享的 route 换链分派，`test_container_restart` 验证 Emby 反代独立标签、重启接口与 Docker/自退出两种重启策略，`test_category_options` 验证智能分类独立标签、下拉选项与非法取值拦截，`test_share_check` 验证分享有效性判定、失效时仅删除 strm 目录内的文件、记录与历史状态更新及检测接口，`test_rule_editor` 验证 category.yaml / tidy.yaml 结构化解析、生成 YAML 往返与可视化编辑器页面元素，`test_smoke` 验证整理/洗版/纠错链路，`test_tmdb` 验证 TMDB 补全、严格模式拦截、候选打分与缓存（假客户端，不消耗配额），`test_folder_fallback` 验证文件名失败时回退上级文件夹、画质标签过滤与季集保留，`test_technical_fields` 验证分辨率/编码/来源/音频/特效提取与文件夹补齐，`test_duplicate_guard` 验证链接级/文件级重复拦截与强制同步，`test_delete_records` 验证单条/批量删除记录且不碰 strm，`test_web` 端到端验证网页静态资源、配置读写持久化、后台任务与记录纠正。
