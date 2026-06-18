#!/bin/bash
echo "========================================"
echo "  万物迁移 24h 全自动生成系统"
echo "========================================"
echo ""

# ====== 在这里填写你的 GLM API Key ======
export AI_API_KEY="在这里粘贴你的GLM_API_KEY"

# 检查 Key 是否已填写
if [ "$AI_API_KEY" = "在这里粘贴你的GLM_API_KEY" ]; then
    echo "[错误] 请先编辑 start.sh, 填写 AI_API_KEY"
    echo "打开 https://open.bigmodel.cn 注册并获取 API Key"
    exit 1
fi

# 检查图片文件夹
mkdir -p images/originals images/migrations

if [ -z "$(ls -A images/originals 2>/dev/null)" ]; then
    echo "[警告] images/originals/ 为空, 请放入原图"
fi
if [ -z "$(ls -A images/migrations 2>/dev/null)" ]; then
    echo "[警告] images/migrations/ 为空, 请放入迁移图"
fi

# 安装依赖
echo "[1/2] 安装 Python 依赖..."
pip install -r requirements.txt -q

echo "[2/2] 启动自动生成..."
echo ""
python main.py --log-level INFO
