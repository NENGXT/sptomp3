#!/bin/zsh
cd "$(dirname "$0")"
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python tools/manage_service.py share --open
echo "按回车键关闭这个窗口；分享服务会继续运行。"
read
