#!/bin/sh
set -eu

source_dir=$(realpath "$1")
mkdir -p "$2"
build_dir=$(realpath "$2")
prefix=$3

# Follow x265's multilib recipe, retaining only the supported 8/10-bit depths.
cmake -S "$source_dir" -B "$build_dir/10bit" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DENABLE_CLI=OFF -DENABLE_LIBNUMA=OFF \
    -DENABLE_PIC=ON -DHIGH_BIT_DEPTH=ON -DMAIN12=OFF \
    -DEXPORT_C_API=OFF -DENABLE_SHARED=OFF
cmake --build "$build_dir/10bit" --parallel 2
mkdir -p "$build_dir/8bit"
ln -sfn ../10bit/libx265.a "$build_dir/8bit/libx265_main10.a"
cmake -S "$source_dir" -B "$build_dir/8bit" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$prefix" -DLIB_INSTALL_DIR=lib \
    -DENABLE_CLI=OFF -DENABLE_LIBNUMA=OFF -DENABLE_PIC=ON \
    -DHIGH_BIT_DEPTH=OFF -DEXPORT_C_API=ON -DENABLE_SHARED=ON \
    -DEXTRA_LIB=x265_main10.a -DEXTRA_LINK_FLAGS=-L. -DLINKED_10BIT=ON
rm -f "$build_dir/8bit/libx265.a"
cmake --build "$build_dir/8bit" --parallel 2
cd "$build_dir/8bit"
mv libx265.a libx265_main.a
printf '%s\n' 'CREATE libx265.a' 'ADDLIB libx265_main.a' \
    'ADDLIB libx265_main10.a' 'SAVE' 'END' | ar -M
cmake --install .
