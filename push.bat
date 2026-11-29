@echo off
chcp 65001 >nul
REM share-organizer 一键构建镜像并推送到 Docker Hub（Windows 本机）
REM 用法（默认用户名 yan11xx）：
REM   push.bat
REM   push.bat v1.0.0
REM 换账号：push.bat <用户名> [标签]，或设 DOCKERHUB_USERNAME 环境变量

cd /d "%~dp0"

set "USERNAME=%~1"
if "%USERNAME%"=="" set "USERNAME=%DOCKERHUB_USERNAME%"
if "%USERNAME%"=="" set "USERNAME=yan11xx"
set "TAG=%~2"
if "%TAG%"=="" set "TAG=%DOCKERHUB_TAG%"
if "%TAG%"=="" set "TAG=latest"
set "IMAGE=%DOCKERHUB_IMAGE%"
if "%IMAGE%"=="" set "IMAGE=share115"

echo ==^> [1/4] 检查 Docker 环境
docker --version >nul 2>&1
if errorlevel 1 (
  echo 错误：未找到 docker，请先安装 Docker Desktop。
  exit /b 1
)

echo ==^> [2/4] 构建镜像 %USERNAME%/%IMAGE%:%TAG%
docker build -t %USERNAME%/%IMAGE%:%TAG% .
if errorlevel 1 exit /b 1
if not "%TAG%"=="latest" docker tag %USERNAME%/%IMAGE%:%TAG% %USERNAME%/%IMAGE%:latest

echo ==^> [3/4] 推送 %USERNAME%/%IMAGE%:%TAG%
docker push %USERNAME%/%IMAGE%:%TAG%
if errorlevel 1 (
  echo 推送失败：请先 docker login，或在 https://hub.docker.com 创建仓库 %IMAGE%
  exit /b 1
)
if not "%TAG%"=="latest" (
  echo ==^> 同步推送 %USERNAME%/%IMAGE%:latest
  docker push %USERNAME%/%IMAGE%:latest
)

echo.
echo ===================================================
echo  推送完成：%USERNAME%/%IMAGE%:%TAG%
echo  服务器部署：
echo    set DOCKERHUB_USERNAME=%USERNAME%
echo    docker compose -f docker-compose.hub.yml up -d
echo ===================================================
