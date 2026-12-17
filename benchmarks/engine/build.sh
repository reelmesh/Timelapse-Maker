#!/usr/bin/env bash
set -euo pipefail
# Toolchain locations are explicit; nothing is installed by this script.
cd "$(dirname "$0")"
build_dir=${1:?usage: build.sh ABSOLUTE_BUILD_DIRECTORY}
mkdir -p "$build_dir"
build_dir=$(realpath "$build_dir")
nvcc -O3 -std=c++17 --fmad=false -arch=sm_75 --allow-unsupported-compiler \
    --cudart shared -Xcompiler=-fPIC -shared gpu.cu -o "$build_dir/libptm_gpu.so"
"${CXX:-g++}" -O3 -std=c++17 -march=native -ffp-contract=off -pthread bench.cpp \
    -L"$build_dir" -lptm_gpu -Wl,-rpath,"$build_dir" -o "$build_dir/cpp"
"${RUSTC:-rustc}" --edition=2024 -C opt-level=3 -C target-cpu=native bench.rs \
    -L native="$build_dir" -l dylib=ptm_gpu -C link-arg=-Wl,-rpath,"$build_dir" -o "$build_dir/rust"
# Compile-only portability check. This target does not claim AMD hardware support.
hipcc -DUSE_HIP -x hip -O3 -ffp-contract=off --offload-arch=gfx1100 \
    -fPIC -shared gpu.cu -o "$build_dir/libptm_hip.so"
