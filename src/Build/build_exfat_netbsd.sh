#!/bin/sh
# Build the standalone exFAT mount helper as an ordinary user.
set -eu

if [ "$(uname -s)" != NetBSD ] || [ "$#" -ne 1 ]; then
    echo "Run $0 OUTPUT_DIRECTORY on NetBSD" >&2
    exit 1
fi

src=$(cd "$(dirname "$0")/.." && pwd)
loop="$src/Driver/Fuse/NetBSD"
mkdir -p "$1"
out=$(cd "$1" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/thatcrypt-exfat.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

# Refuse a ReFUSE version that bypasses any of our three hooks.
nm /usr/lib/librefuse.a >"$work/symbols"
for symbol in puffs_mainloop puffs_mount puffs_init; do
    if ! grep -q " U $symbol\$" "$work/symbols"; then
        echo "Unsupported librefuse.a (missing $symbol)" >&2
        exit 1
    fi
done

# SHA512 from pkgsrc filesystems/fuse-exfat/distinfo.
archive="$work/exfat.tar.gz"
if [ -n "${EXFAT_SOURCE:-}" ]; then
    cp "$EXFAT_SOURCE" "$archive"
else
    curl -fLsS --retry 2 -o "$archive" https://codeload.github.com/relan/exfat/tar.gz/refs/tags/v1.4.0
fi
if [ "$(sha512 -q "$archive")" != 70a951c878e3eb9173c8bc24908da1a64e4e83990b4ae3bb53a9f20e9d618f30ef7e93e818f0387fe9a76a87c8ba970aa2d8728c386865fe658d76c1bee830ae ]; then
    echo "Unexpected exFAT archive checksum" >&2
    exit 1
fi

cd "$work"
tar xzf exfat.tar.gz
cd exfat-1.4.0
printf '%s\n' '#define VERSION "1.4.0"' '#define FUSE_USE_VERSION 26' >libexfat/config.h
cc -O2 -Ilibexfat -c libexfat/*.c fuse/main.c "$src/Build/NetBSD/ExfatPuffs.c"

# Static ReFUSE keeps the three overrides local to this executable.
c++ -std=gnu++14 -O2 -I"$loop" -o mount.exfat ./*.o "$loop/PuffsLoop.cpp" \
    "$src/Build/NetBSD/ExfatLoop.cpp" -Wl,--wrap=puffs_mainloop,--wrap=puffs_mount,--wrap=puffs_init \
    /usr/lib/librefuse.a -lpuffs -lprop -lutil -pthread
install -m 755 -s mount.exfat "$out/mount.exfat"
install -m 644 COPYING "$out/exfat-COPYING"
