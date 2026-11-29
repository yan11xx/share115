@echo off
chcp 65001 >nul
REM share-organizer 一键部署（Windows 本机 / Git Bash 环境）
REM 用法：双击运行，或命令行：deploy.bat

cd /d "%~dp0"

echo ==^> [1/5] 检查 Docker 环境
docker --version >nul 2>&1
if errorlevel 1 (
  echo 错误：未找到 docker，请先安装 Docker Desktop 并启动。
  exit /b 1
)
docker compose version >nul 2>&1
if errorlevel 1 (
  echo 错误：docker compose 不可用，请确认 Docker Desktop 已启用 Compose 插件。
  exit /b 1
)

echo ==^> [2/5] 准备目录与配置文件
if not exist config mkdir config
if not exist data\strm mkdir data\strm
if not exist config\config.yaml copy /Y config\config.yaml.example config\config.yaml >nul
if not exist config\category.yaml copy /Y config\category.yaml.example config\category.yaml >nul
if not exist config\tidy.yaml copy /Y config\tidy.yaml.example config\tidy.yaml >nul

echo ==^> [3/5] 构建镜像
docker compose build
if errorlevel 1 exit /b 1

echo ==^> [4/5] 启动容器
docker compose up -d
if errorlevel 1 exit /b 1

echo ==^> [5/5] 等待服务就绪
echo.
echo ===================================================
echo  部署完成，打开 Web 控制台：
echo    http://localhost:9120
echo  数据目录：.\data
echo  查看日志：docker compose logs -f share-organizer
echo ===================================================
echo.
pause
