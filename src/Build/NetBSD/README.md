# ThatCrypt for NetBSD

ThatCrypt is a terminal application for VeraCrypt file containers. The port
has been built and tested on NetBSD 11.1 amd64. NetBSD builds use wxBase for
the console interface and exclude GUI code, GTK, X11 and desktop launchers.
The port keeps the upstream volume format and encryption implementations.

## Build and install

Use a NetBSD system with the compiler and development files from the `comp`
set. The kernel needs PUFFS, `/dev/putter` and at least one available `vnd`
device with both block and character nodes. Inspect the configurations with
`sudo vndconfig -l`. Each open volume uses one device, including during FFS
and exFAT formatting.

As root, install the build dependencies from pkgsrc.

```sh
pkgin install gmake pkgconf yasm pcsc-lite curl sudo
```

From the repository root, build as an ordinary user in a path without spaces.
Use an account authorized to run the mount service through sudo.

```sh
sh src/Build/build_thatcrypt_netbsd.sh
src/Main/thatcrypt --test
sudo gmake -C src WXSTATIC=1 install
```

The build script downloads wxWidgets 3.2.10, verifies its SHA-256 digest
and builds only the static wxBase library. It caches the sources under
`src/.netbsd` and build products under `src/wxrelease`. To use a local
source tree, set `WX_ROOT` to the directory containing `configure`.
`JOBS` controls parallelism and defaults to 4.

The default installation includes `/usr/local/bin/thatcrypt`,
`man thatcrypt` and files under `/usr/local/share/doc/thatcrypt`.
For a staged install, add `DESTDIR="$PWD/stage"` to the install command.
For a different final prefix, set `PREFIX` for both the initial build and
the install. Rebuild from a clean tree after changing it. The binary uses
the compiled prefix to find the exFAT helper.

### Optional exFAT support

```sh
sudo pkgin install fuse-exfat
sh src/Build/build_exfat_netbsd.sh src/.netbsd/exfat
sudo gmake -C src WXSTATIC=1 EXFAT_DIR=.netbsd/exfat install
```

The pkgsrc package supplies `/usr/pkg/sbin/mkexfatfs` for creation and
`exfatfsck` for checking. Mounting uses ThatCrypt's separate
`/usr/local/libexec/thatcrypt/mount.exfat`. The build script verifies the
exFAT 1.4.0 archive with SHA-512 and links the helper with the base system's
static ReFUSE library. Set `EXFAT_SOURCE` to the downloaded archive for
an offline build.

The helper uses synchronous PUFFS request handling and forwards file system
flushes. Its executable and all parent directories must be root-owned, free
of symlinks and without group or other write permission. The CLI does not
fall back to a generic FUSE mount helper. With no helper installed, use
`--filesystem=none` for device access.

## Create, open and close a container

Use an unused file name and a private, empty mount directory. Run the
commands as the user who should own the files. ThatCrypt requests
administrative privileges when it needs them.

```sh
thatcrypt --create --size=256M --filesystem=FFS2 vault.hc
mkdir -m 700 vault
thatcrypt vault.hc vault
thatcrypt --list vault.hc
thatcrypt --volume-properties vault.hc
echo "first write" > vault/message
thatcrypt --unmount vault.hc
thatcrypt --mount-options=ro vault.hc vault
cat vault/message
thatcrypt --unmount vault.hc
```

The prompts let you choose the volume type, encryption algorithm, key
derivation function, password, PIM and keyfiles. Press Enter for the
default PIM and again for no keyfiles. Store any chosen keyfiles separately.
Use `--random-source=/dev/urandom` to supply random bytes in place of the
random typing prompt. If you omit the mount directory, accept the default
to use the next free `/mnt/thatcryptN`.

The C locale defaults to UTF-8 for paths. For names stored in a different
encoding, select the matching locale before running ThatCrypt. If a command
argument cannot be decoded, the CLI exits before acting on any volumes.

| `--filesystem` | During creation | When opening |
| --- | --- | --- |
| Omitted | FFSv1 by default | Detect FFS, FAT or exFAT |
| `FFS1`, `UFS1`, `FFS`, `UFS` | NetBSD FFSv1 | Mount as `ffs` |
| `FFS2`, `UFS2` | NetBSD FFSv2 | Mount as `ffs` |
| `FAT`, `msdos` | Built-in FAT formatter | Mount as `msdos` |
| `exFAT` | Run `mkexfatfs` | Use the optional helper |
| `none` | Leave the data area unformatted | Attach only a decrypted virtual device |

Names are case insensitive. `FFSv1`, `UFSv1`, `FFSv2` and `UFSv2` also work.
`--filesystem=auto` requests detection when opening. Size suffixes such as
`M` and `G` denote MiB and GiB. Headers occupy part of the container.

## Other operations

- Use `thatcrypt --mount-options=ro,headerbak vault.hc vault` to open
  read-only through the embedded backup header.
- Use `thatcrypt --mount-options=ro --filesystem=none vault.hc`, then
  `thatcrypt --list vault.hc` to find the decrypted `vnd` device.
  Close it with `thatcrypt --unmount vault.hc` when finished.
- Use `thatcrypt --change vault.hc` on a closed volume to change credentials.
  `--hash` selects the current key derivation function and `--new-hash`
  selects its replacement.
- For scripts, `--non-interactive --stdin` reads the password from the
  first line of standard input. Pass the remaining options explicitly.
  Command-line passwords can appear in process listings and shell history.
- Read `thatcrypt --help` before creating a hidden volume. An outer volume
  opened for writing needs hidden volume protection to avoid overwriting
  hidden data. Do not use `--quick` for that outer volume.

### Mount a list of favorites

Use `thatcrypt --auto-mount=favorites` to open a list of containers. The
CLI reads `Favorite Volumes.xml` from `$XDG_CONFIG_HOME/ThatCrypt` or,
by default, `$HOME/.config/ThatCrypt`. Set the paths to an existing
container and mount directory. Keep passwords out of this file.

```xml
<VeraCrypt>
  <favorites>
    <volume slotnumber="5" mountpoint="/home/alex/vault" readonly="1" system="0">/home/alex/vault.hc</volume>
  </favorites>
</VeraCrypt>
```

Use `thatcrypt --list --slot=5` to inspect this volume and
`thatcrypt --unmount --slot=5` to close just that slot.

## Operation and limits

The volume service decrypts sectors on demand through a private PUFFS image.
ThatCrypt attaches the image to a `vnd` in file I/O mode. It formats FFS
directly on the image with `newfs -F` under the caller's identity. Mounts
use `nodev,nosuid`. The exFAT helper also applies `noexec`. Use
`--mount-options=ro` for read-only access through all layers.

Close files and move any working directories out of the mount before
unmounting. If a volume is busy, release the open handles and retry
`thatcrypt --unmount vault.hc`. Use the CLI for the full teardown.
Avoid manually detaching devices or removing auxiliary mount directories.
An unqualified `--unmount` requests closure of all listed volumes.

The supported use case is file containers. There is no disk discovery,
system encryption or graphical interface on NetBSD. Other operating systems
also need support for the file system inside a container. FAT or exFAT can
be useful for sharing data across systems.

## Verify the port

Run these commands from the repository root after building. Use a Python 3
interpreter and a dedicated test host with a free `vnd`. The integration
suite needs root or passwordless sudo and compares mount and device state
before and after each case. Keep other mount activity idle while it runs.

```sh
src/Main/thatcrypt --test
python3 Tests/test_volume_read.py --build-dir src --require-thread-pool
python3 Tests/test_backup_header_retry.py --build-dir src
python3 Tests/test_encryption_thread_pool_exceptions.py
python3 Tests/test_encryption_thread_pool_lifecycle.py
mkdir -p "$HOME/thatcrypt-test"
TMPDIR="$HOME/thatcrypt-test" python3 Tests/test_netbsd_containers.py --binary src/Main/thatcrypt
sudo "$(command -v python3)" Tests/test_stdin_password.py --veracrypt "$PWD/src/Main/thatcrypt" --require-locales
```

The first four Python tests run without elevated privileges. They check
known volume data, backup header retries, and worker failure and shutdown
handling. Omit `--require-thread-pool` on single-CPU systems. Use a test directory
with at least 5 GiB free for the sparse file cases. Install the optional
helper under the default prefix to include the exFAT mount tests. After a
default installation, omit `--binary` to test `/usr/local/bin/thatcrypt`.
