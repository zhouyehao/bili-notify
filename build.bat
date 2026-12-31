@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] 安装 PyInstaller（若已安装会跳过）...
python -m pip install pyinstaller >nul

echo [2/3] 打包 BiliMonitor.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed --icon "assets\app.ico" --name BiliMonitor --add-data "ai/manifest.json;ai" --add-data "assets\app.ico;assets" --add-data "web;web" app.py
if errorlevel 1 (
    echo 打包失败
    pause
    exit /b 1
)

echo [3/3] 复制到运行目录 ...
copy /Y "dist\BiliMonitor.exe" "监控室的老大爷.exe" >nul

echo 完成：%~dp0监控室的老大爷.exe
pause
