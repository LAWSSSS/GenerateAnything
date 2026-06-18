@echo off
chcp 65001 >nul
echo ========================================
echo   万物迁移 24h 全自动生成系统
echo ========================================
echo.

REM ====== 在这里填写你的 GLM API Key ======
set AI_API_KEY=bd9ca960661b4370a3771fb2be76b754.QS4mIKQTsGwDg86D

REM 检查 Key 是否已填写
if "%AI_API_KEY%"=="" (
    echo [错误] 请先编辑 start.bat, 填写 AI_API_KEY
    echo 打开 https://open.bigmodel.cn 注册并获取 API Key
    pause
    exit /b 1
)

REM 检查图片文件夹
if not exist "images\originals" (
    mkdir "images\originals"
    echo [警告] 请将原图放入 images\originals\ 文件夹
)
if not exist "images\migrations" (
    mkdir "images\migrations"
    echo [警告] 请将迁移图放入 images\migrations\ 文件夹
)

REM 安装依赖
echo [1/2] 安装 Python 依赖...
pip install -r requirements.txt -q
if errorlevel 1 (
    echo [错误] pip install 失败, 请确认 Python 已安装
    pause
    exit /b 1
)

echo [2/2] 启动自动生成...
echo.
python main.py --log-level INFO

pause
