#!/bin/sh
pip install --quiet --upgrade "yt-dlp[default]" || echo "No se pudo actualizar yt-dlp; se usa la versión instalada"
exec python worker.py
