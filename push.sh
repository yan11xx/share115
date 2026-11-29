#!/usr/bin/env bash
# share-organizer 一键构建镜像并推送到 Docker Hub
# 用法（默认用户名 yan11xx）：
#   ./push.sh                  # 推 yan11xx/share115:latest
#   ./push.sh v1.0.0           # 同时推 v1.0.0 和 latest
#   ./push.sh --login          # 先 docker login 再推
#   ./push.sh --no-cache       # 无缓存构建
# 换账号：./push.sh <用户名> [标签]，或设 DOCKERHUB_USERNAME 环境变量
set -euo pipefail

cd "$(dirname "$0")"

DO_LOGIN=0
NO_CACHE=""
POSITIONAL=()
for arg in "$@"; do
  case "$arg" in
    --login) DO_LOGIN=1 ;;
    --no-cache) NO_CACHE="--no-cache" ;;
    -h|--help)
      echo "用法: ./push.sh [DockerHub用户名] [标签] [--login] [--no-cache]"
      echo "也可设置环境变量 DOCKERHUB_USERNAME / DOCKERHUB_IMAGE / DOCKERHUB_TAG"
      exit 0 ;;
    *) POSITIONAL+=("$arg") ;;
  esac
done

USERNAME="${POSITIONAL[0]:-${DOCKERHUB_USERNAME:-yan11xx}}"
TAG="${POSITIONAL[1]:-${DOCKERHUB_TAG:-latest}}"
IMAGE="${DOCKERHUB_IMAGE:-share115}"

if [ -z "$USERNAME" ]; then
  echo "错误：缺少 Docker Hub 用户名。" >&2
  echo "用法: ./push.sh <用户名> [标签]，或设置 DOCKERHUB_USERNAME。" >&2
  exit 1
fi

echo "==> [1/4] 检查 Docker 环境"
if ! command -v docker >/dev/null 2>&1; then
  echo "错误：未找到 docker。" >&2
  exit 1
fi

if [ "$DO_LOGIN" -eq 1 ]; then
  echo "==> 登录 Docker Hub（按提示输入用户名/密码或 Access Token）"
  docker login
fi

echo "==> [2/4] 构建镜像 ${USERNAME}/${IMAGE}:${TAG}"
# shellcheck disable=SC2086
docker build $NO_CACHE -t "${USERNAME}/${IMAGE}:${TAG}" .

# 非 latest 标签时，额外打一个 latest，方便服务器默认拉取
PUSH_LATEST=0
if [ "$TAG" != "latest" ]; then
  docker tag "${USERNAME}/${IMAGE}:${TAG}" "${USERNAME}/${IMAGE}:latest"
  PUSH_LATEST=1
fi

echo "==> [3/4] 推送 ${USERNAME}/${IMAGE}:${TAG}"
if ! docker push "${USERNAME}/${IMAGE}:${TAG}"; then
  echo "" >&2
  echo "推送失败：多半是未登录或仓库不存在。" >&2
  echo "  - 登录：docker login（或 ./push.sh ${USERNAME} --login）" >&2
  echo "  - 仓库：先在 https://hub.docker.com 创建名为 ${IMAGE} 的仓库" >&2
  exit 1
fi
if [ "$PUSH_LATEST" -eq 1 ]; then
  echo "==> 同步推送 ${USERNAME}/${IMAGE}:latest"
  docker push "${USERNAME}/${IMAGE}:latest"
fi

echo ""
echo "==================================================="
echo " 推送完成"
echo "   镜像：${USERNAME}/${IMAGE}:${TAG}"
if [ "$PUSH_LATEST" -eq 1 ]; then
  echo "   同时已更新：${USERNAME}/${IMAGE}:latest"
fi
echo " 服务器拉取部署："
echo "   DOCKERHUB_USERNAME=${USERNAME} docker compose -f docker-compose.hub.yml up -d"
echo "==================================================="
