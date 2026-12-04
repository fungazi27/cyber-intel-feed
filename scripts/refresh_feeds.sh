#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../backend"
source ./cti_feed/bin/activate
python rss_aggregatory.py
