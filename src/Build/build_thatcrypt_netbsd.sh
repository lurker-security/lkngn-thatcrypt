#!/bin/sh
# Build the NetBSD CLI and its static, GUI-free wxBase dependency.
set -eu

if [ "$(uname -s)" != NetBSD ]; then
    echo "Build ThatCrypt on NetBSD" >&2
    exit 1
fi

jobs=${JOBS:-4}
case "$jobs" in
    *[!0-9]*|0*) echo "JOBS must be a positive integer" >&2; exit 1 ;;
esac
if [ -n "${WX_ROOT:-}" ]; then
    WX_ROOT=$(cd "$WX_ROOT" && pwd)
fi
cd "$(dirname "$0")/.."
case "$PWD" in
    *" "*) echo "Use a source directory without spaces" >&2; exit 1 ;;
esac

version=3.2.10
root=${WX_ROOT:-"$PWD/.netbsd/wxWidgets-$version"}
if [ -z "${WX_ROOT:-}" ] && [ ! -x "$root/configure" ]; then
    mkdir -p .netbsd
    work=$(mktemp -d "$PWD/.netbsd/download.XXXXXXXX")
    trap 'rm -rf "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    archive="$work/wxWidgets.tar.bz2"
    curl -fLsS --retry 2 -o "$archive" \
        "https://github.com/wxWidgets/wxWidgets/releases/download/v$version/wxWidgets-$version.tar.bz2"
    if [ "$(sha256 -q "$archive")" != d66e929569947a4a5920699539089a9bda83a93e5f4917fb313a61f0c344b896 ]; then
        echo "Unexpected wxWidgets archive checksum" >&2
        exit 1
    fi
    tar xjf "$archive" -C "$work"
    mv "$work/wxWidgets-$version" "$root"
fi

# wxbuild recreates its output directory. Keep it inside this checkout.
build="$PWD/wxrelease"
if [ ! -x "$build/wx-config" ] || [ ! -s "$build/lib/libwx_baseu-3.2.a" ]; then
    gmake -j"$jobs" WXSTATIC=1 WX_BUILD_DIR="$build" WX_ROOT="$root" wxbuild
fi
gmake -j"$jobs" WXSTATIC=1 WX_BUILD_DIR="$build"
Main/thatcrypt --version
