#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
sdk=${1:?usage: build_direct.sh EXTRACTED_HEADER_ROOT APP_DIRECTORY}
app_dir=${2:?usage: build_direct.sh EXTRACTED_HEADER_ROOT APP_DIRECTORY}
mkdir -p "$app_dir/bin"
# Same host libraries as the CLI baseline; copies under lib/ are an isolated packaging experiment.
g++ -O3 -std=c++17 -march=native -ffp-contract=off -pthread direct.cpp \
    -I"$sdk/usr/include/ffmpeg" -L"$app_dir/lib" \
    -Wl,--disable-new-dtags '-Wl,-rpath,$ORIGIN/../lib' \
    -l:libavformat.so.62 -l:libavcodec.so.62 -l:libswscale.so.9 -l:libavutil.so.60 \
    -o "$app_dir/bin/ptm-direct"
