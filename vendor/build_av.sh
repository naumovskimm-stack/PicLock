#!/bin/bash
# Builds the small, LGPL-only "av" for PicLock. Run in Git Bash:  bash build.sh <empty work folder>
# Needs Visual Studio Build Tools (C++) and Python 3.12+. About 5 minutes. Downloads w64devkit and nasm (build tools only).
set -e
HERE=$(cd "$(dirname "$0")" && pwd); mkdir -p "$1"; S=$(cd "$1" && pwd); W=$(cygpath -m "$S"); cd "$S"
PYTHON=${PYTHON:-python}
# the two sources: beside this script, or fetched there (their checksums are checked)
[ -f "$HERE/ffmpeg-9.1.tar.xz" ] || curl -fsSL -o "$HERE/ffmpeg-9.1.tar.xz" https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz
[ -f "$HERE/av-19.1.0.tar.gz" ] || curl -fsSL -o "$HERE/av-19.1.0.tar.gz" "$("$PYTHON" -I -c 'import json,urllib.request; print([u["url"] for u in json.load(urllib.request.urlopen("https://pypi.org/pypi/av/19.1.0/json"))["urls"] if u["packagetype"]=="sdist"][0])')"
mkdir -p src tmp tools/nasm m ff/lib ff/include
curl -fsSL -o tools/w64.exe https://github.com/skeeto/w64devkit/releases/download/v2.12.1/w64devkit-x64-2.12.1.7z.exe
curl -fsSL -o tools/nasm.zip https://www.nasm.us/pub/nasm/releasebuilds/2.16.03/win64/nasm-2.16.03-win64.zip
MSYS2_ARG_CONV_EXCL='*' tools/w64.exe -y "-o$(cygpath -w "$S/tools")" >/dev/null
(cd "$HERE" && sha256sum -c -) <<SUMS
1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433 *ffmpeg-9.1.tar.xz
ad3b5d28670c1fe1ea8d4754f723ed9a05748fc882ff1af41455c9c76e6262b8 *av-19.1.0.tar.gz
SUMS
"$PYTHON" -m venv venv; VPY=$S/venv/Scripts/python.exe
"$VPY" -m pip install -q "setuptools>=78" wheel "cython>=3.3,<4"
"$VPY" -I -m zipfile -e tools/nasm.zip tools/nasm
"$VPY" -I -c "import sys,tarfile
for f in sys.argv[1:]: tarfile.open(f).extractall('src',filter='data')" "$(cygpath -m "$HERE/ffmpeg-9.1.tar.xz")" "$(cygpath -m "$HERE/av-19.1.0.tar.gz")"

# 1. ffmpeg: only DNxHD in .mov. No --enable-gpl, no --enable-nonfree, no outside libraries.
(
  export PATH=/usr/bin:$S/tools/w64devkit/bin:$S/tools/nasm/nasm-2.16.03 TMPDIR=$W/tmp TMP=$W/tmp TEMP=$W/tmp
  cd m
  ../src/ffmpeg-9.1/configure --target-os=mingw32 --arch=x86_64 --enable-shared --disable-static \
    --disable-programs --disable-doc --disable-autodetect --disable-network --disable-debug --disable-everything \
    --enable-w32threads --enable-decoder=dnxhd --enable-demuxer=mov --enable-parser=dnxhd --enable-protocol=file \
    --extra-ldflags=-static-libgcc > configure.log
  grep -q "License: LGPL version 2.1 or later" configure.log
  # make is a Windows program: it needs C:/ paths, not /c/
  sed -i "s#$S#$W#g; s#^SRC_PATH=.*#SRC_PATH=$W/src/ffmpeg-9.1#" ffbuild/config.mak; sed -i "s#$S#$W#g" Makefile
  make -j"$(nproc)" > make.log 2>&1
  strip lib*/*-[0-9]*.dll
)
# "make install" fails in Git Bash, so copy by hand
for l in avcodec avformat avutil avfilter avdevice swscale swresample; do
  mkdir -p ff/include/lib$l; cp src/ffmpeg-9.1/lib$l/*.h ff/include/lib$l/
  cp m/lib$l/lib$l.dll.a ff/lib/$l.lib
done
cp m/libavutil/avconfig.h m/libavutil/ffversion.h ff/include/libavutil/

# 2. PyAV, unchanged except its version name and that the DLLs and licence travel in the wheel
cd src/av-19.1.0
cp "$S"/m/lib*/*-[0-9]*.dll av/; cp ../ffmpeg-9.1/COPYING.LGPLv2.1 av/FFMPEG-COPYING.LGPLv2.1.txt
sed -i 's/"19\.1\.0"/"19.1.0+piclock1"/' av/about.py
sed -i 's/^package_data = .*"\*.typed"/&, "*.dll", "*.txt"/' setup.py
"$VPY" setup.py --ffmpeg-dir="$W/ff" bdist_wheel -d "$W/wheel" > "$S/wheel.log" 2>&1
ls -la "$S/wheel"
