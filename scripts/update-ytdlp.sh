#!/usr/bin/env sh
set -eu
python -m pip install --upgrade yt-dlp
python scripts/pin-ytdlp.py
