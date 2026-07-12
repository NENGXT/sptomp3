#!/bin/zsh
cd "$(dirname "$0")"
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python tools/manage_service.py start --open
