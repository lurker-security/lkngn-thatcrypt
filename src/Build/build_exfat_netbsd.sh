#!/bin/sh
# Build optional, standalone exFAT utilities for NetBSD. Do not replace
# pkgsrc binaries: the system mount helper can be linked to base ReFUSE.
set -eu
if [ "$(uname -s)" != NetBSD ] || [ "$#" -ne 1 ]; then
    echo "Usage: $0 OUTPUT_DIRECTORY (on NetBSD)" >&2
    exit 1
fi

mkdir -p "$1"
out=$(cd "$1" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/veracrypt-exfat.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

# SHA512 from pkgsrc filesystems/fuse-exfat/distinfo for v1.4.0.
cd "$work"
curl -fLsS -o exfat.tar.gz https://codeload.github.com/relan/exfat/tar.gz/refs/tags/v1.4.0
if [ "$(sha512 -q exfat.tar.gz)" != 70a951c878e3eb9173c8bc24908da1a64e4e83990b4ae3bb53a9f20e9d618f30ef7e93e818f0387fe9a76a87c8ba970aa2d8728c386865fe658d76c1bee830ae ]; then
    echo "exFAT archive checksum mismatch" >&2
    exit 1
fi
tar xzf exfat.tar.gz
cd exfat-1.4.0
autoreconf -fi
libdir=$(pkg-config --variable=libdir fuse)
LDFLAGS="-Wl,-R$libdir" ./configure
gmake -C libexfat
gmake -C mkfs
gmake -C fuse
if ! ldd fuse/mount.exfat-fuse | grep -q 'libperfuse\.so'; then
    echo "NetBSD requires pkgsrc libfuse with perfuse for exFAT mounts" >&2
    exit 1
fi
install -m 755 -s fuse/mount.exfat-fuse mkfs/mkexfatfs "$out/"
