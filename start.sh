#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
echo "Starting Parent Name Extractor on http://0.0.0.0:5000 ..."
python3 app.py

