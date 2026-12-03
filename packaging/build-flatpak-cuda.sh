#!/bin/sh
# Local optional CUDA build: SDK ABI, host nvcc/header as build inputs only, runtime driver extension.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
build="$root/build-native-foundation"
app="$build/app"
test -f "$app/metadata"
command -v nvcc >/dev/null
header=${CUDA_HEADER:-/usr/include/cuda.h}
test -f "$header"
inputs=$(mktemp -d "$build/cuda-inputs-XXXXXX")
trap 'rm -rf -- "$inputs"' EXIT HUP INT TERM
cp "$header" "$inputs/cuda.h"
nvcc -ptx -O3 --fmad=false -arch=compute_75 native/kernels.cu -o "$inputs/timelapse-kernels.ptx"
nvcc -ptx -O3 --fmad=false -arch=compute_75 native/spatial.cu -o "$inputs/timelapse-spatial.ptx"
flatpak build --readonly --filesystem="$root" --env=PTM_CUDA_INPUTS="$inputs" --env=PTM_ROOT="$root" "$app" sh -eu -c '
    set -- /usr/lib/*/GL/nvidia*/lib/libcuda.so.1
    test "$#" = 1 && test -f "$1"
    c++ -std=c++17 -O3 -fPIC -shared -I"$PTM_CUDA_INPUTS" -I"$PTM_ROOT/native" \
        "$PTM_ROOT/native/cuda_backend.cpp" "$1" -o "$PTM_CUDA_INPUTS/timelapse-cuda.so"
'
mkdir -p "$app/files/lib/timelapse-maker"
install -m 755 "$inputs/timelapse-cuda.so" "$app/files/lib/timelapse-maker/"
install -m 644 "$inputs/timelapse-kernels.ptx" "$app/files/lib/timelapse-maker/"
install -m 644 "$inputs/timelapse-spatial.ptx" "$app/files/lib/timelapse-maker/"
printf '%s\n' 'Built optional CUDA module with the Flatpak SDK; compiler headers and driver library are not bundled.'
