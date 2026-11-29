#!/usr/bin/env bash
# share-organizer 一键部署：构建镜像 + 启动 Web 控制台
# 用法：
#   ./deploy.sh              # 构建 + 启动 + 等待就绪
#   ./deploy.sh --no-cache   # 无缓存重新构建
#   ./deploy.sh --logs       # 启动后跟随日志（Ctrl+C 退出跟随，不影响容器）
#   ./deploy.sh --stop       # 停止容器
set -euo pipefail

cd "$(dirname "$0")"

NO_CACHE=""
FOLLOW_LOGS=0
STOP_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --no-cache) NO_CACHE="--no-cache" ;;
    --logs) FOLLOW_LOGS=1 ;;
    --stop) STOP_ONLY=1 ;;
    -h|--help)
      echo "用法: ./deploy.sh [--no-cache] [--logs] [--stop]"
      exit 0 ;;
    *) echo "未知参数: $arg（用 --help 查看用法）" >&2; exit 1 ;;
  esac
done

if [ "$STOP_ONLY" -eq 1 ]; then
  echo "==> 停止容器"
  if docker compose version >/dev/null 2>&1; then COMPOSE="docker compose"
  elif command -v docker-compose >/dev/null 2>&1; then COMPOSE="docker-compose"
  else COMPOSE="docker compose"; fi
  $COMPOSE down
  echo "已停止（数据保留在 ./data）"
  exit 0
fi

echo "==> [1/5] 检查 Docker 环境"
if ! command -v docker >/dev/null 2>&1; then
  echo "错误：未找到 docker，请先安装 Docker Engine / Docker Desktop。" >&2
  exit 1
fi
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "错误：未找到 docker compose 插件或 docker-compose 命令。" >&2
  exit 1
fi
echo "    docker : $(docker --version)"
echo "    compose: $($COMPOSE version)"

echo "==> [2/5] 准备目录与配置文件"
mkdir -p config data/strm
if [ ! -f config/config.yaml ]; then
  cp config/config.yaml.example config/config.yaml
  echo "    已生成 config/config.yaml（首次使用请到网页填写配置）"
fi
[ -f config/category.yaml ] || cp config/category.yaml.example config/category.yaml
[ -f config/tidy.yaml ] || cp config/tidy.yaml.example config/tidy.yaml

echo "==> [3/5] 构建镜像"
# shellcheck disable=SC2086
$COMPOSE build $NO_CACHE

echo "==> [4/5] 启动容器"
$COMPOSE up -d

echo "==> [5/5] 等待服务就绪"
URL="http://127.0.0.1:9120/api/config"
READY=0
for i in $(seq 1 30); do
  if command -v curl >/dev/null 2>&1; then
    curl -fsS "$URL" >/dev/null 2>&1 && { READY=1; break; }
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import urllib.request;urllib.request.urlopen('$URL',timeout=2)" >/dev/null 2>&1 && { READY=1; break; }
  fi
  sleep 1
done
if [ "$READY" -eq 1 ]; then
  echo "    服务已就绪"
else
  echo "    警告：30 秒内未探测到服务，请检查日志：docker compose logs -f" >&2
fi

# 尝试获取可访问的主机 IP（Linux 用 hostname -I，macOS 回退到提示）
HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -z "$HOST_IP" ] && HOST_IP="<服务器IP>"
echo ""
echo "==================================================="
echo " 部署完成，打开 Web 控制台："
echo "   http://${HOST_IP}:9120"
echo " 数据目录：./data（SQLite 记录 + 网页配置 + TMDB 缓存）"
echo " strm 目录：./data/strm（对应宿主机媒体库挂载）"
echo " 查看日志：docker compose logs -f share-organizer"
echo "==================================================="

if [ "$FOLLOW_LOGS" -eq 1 ]; then
  echo ""
  echo ">>> 跟随容器日志（Ctrl+C 退出）"
  $COMPOSE logs -f share-organizer
fi
