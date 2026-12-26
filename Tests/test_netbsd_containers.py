#!/usr/bin/env python3
"""Exercise file containers on an otherwise idle NetBSD test host.

Run as root or a user with passwordless sudo. The tests create temporary
containers, use a free vnd, and check that mount and vnd state are restored.
  python3 Tests/test_netbsd_containers.py --binary src/Main/thatcrypt
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET


PASSWORD = b"Disposable NetBSD test volume only"
EXFAT_HELPER = Path("/usr/local/libexec/thatcrypt/mount.exfat")
AUTH = ["--stdin", "--pim=1", "--hash=sha512", "--keyfiles="]
SUDO = [] if os.geteuid() == 0 else ["sudo", "-n"]


def run(*args, password=None, fail=False):
    result = subprocess.run(args, input=password + b"\n" if password else b"",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=120)
    output = result.stdout.decode("utf-8", "replace")
    if result.returncode != (1 if fail else 0):
        raise AssertionError(f"{args} exited with {result.returncode}\n{output}")
    return output


def devices():
    return (run(*SUDO, "/usr/sbin/vndconfig", "-l"),
            sorted(line for line in run("/sbin/mount").splitlines()
                   if ".veracrypt_aux_mnt-" in line))


@unittest.skipUnless(sys.platform.startswith("netbsd"), "requires NetBSD")
class Console(unittest.TestCase):
    def test_console_only(self):
        self.assertIn("ThatCrypt", run(self.binary, "--version"))
        help_text = run(self.binary, "--help")
        self.assertIn("thatcrypt --create", help_text)
        self.assertIn("--non-interactive --stdin", help_text)
        self.assertNotIn("system: Mount partition", help_text)
        for option in ("--explore", "--background-task"):
            run(self.binary, option, "--version", fail=True)
        output = run(self.binary, "--list", "--mount-options=system", fail=True)
        self.assertIn("Unknown option: system", output)
        libraries = run("/usr/bin/ldd", self.binary)
        self.assertNotRegex(libraries, r"-l(?:X11|gtk|wx_gtk|fuse|refuse|perfuse)")
        # Standalone launcher names used by the graphical filesystem checker.
        launchers = {"xterm", "gnome-terminal", "xfce4-terminal", "xdg-open"}
        self.assertFalse(launchers.intersection(run("/usr/bin/strings", self.binary).splitlines()))

    def test_token_help(self):
        output = run(self.binary, "--non-interactive", "--list-securitytoken-keyfiles",
                     "--token-lib=/nonexistent/thatcrypt-token.so", fail=True)
        self.assertIn("--token-lib=", output)
        self.assertNotIn("Settings", output)

    @patch.dict(os.environ, LC_ALL="C.UTF-8")
    def test_invalid_argument(self):
        # Exercise a read-only command with an invalid path. Losing
        # the positional argument could expand a targeted operation to all.
        output = run(self.binary, "--list", b"invalid-\xff.hc", fail=True)
        self.assertIn("Check LC_CTYPE", output)
        self.assertNotIn("will be ignored", output)


@unittest.skipUnless(sys.platform.startswith("netbsd"), "requires NetBSD")
class Containers(unittest.TestCase):
    def setUp(self):
        self.before = devices()
        self.work = Path(tempfile.mkdtemp(prefix="vc-netbsd-"))
        self.volume = self.work / "volume with spaces.hc"
        self.mnt = self.work / "mnt"
        self.mnt.mkdir()
        self.addCleanup(self.cleanup)

    def vc(self, *args, **kwargs):
        return run(self.binary, "--non-interactive", *args, **kwargs)

    def cleanup(self):
        # Never unmount unrelated volumes or recurse into a live filesystem.
        if devices() != self.before:
            listing = self.vc("--list")
            for path in self.work.glob("*.hc"):
                if str(path) in listing:
                    self.vc("--unmount", path)
        self.assertFalse(self.mnt.is_mount(), f"still mounted at {self.mnt}")
        self.assertEqual(devices(), self.before, f"check mounts for {self.work}")
        shutil.rmtree(self.work)

    def create(self, *options, size="32M", algorithm="AES", auth=AUTH):
        self.vc("--create", self.volume, "--size=" + size, "--volume-type=normal",
                "--encryption=" + algorithm, "--random-source=/dev/urandom",
                *auth, *options, password=PASSWORD)
        self.assertEqual(devices(), self.before)

    def open(self, *options, raw=False, password=PASSWORD, auth=AUTH):
        target = ["--filesystem=none"] if raw else [self.mnt]
        self.vc("--mount", *auth, "--protect-hidden=no", *options,
                self.volume, *target, password=password)
        listing = self.vc("--list", self.volume)
        self.assertIn(str(self.volume), listing)
        self.assertEqual(self.mnt.is_mount(), not raw)
        device = re.search(r" (/dev/vnd[0-9]+[a-z]) ", listing)
        self.assertIsNotNone(device, listing)
        return device.group(1)

    def close(self):
        self.vc("--unmount", self.volume)
        self.vc("--list", self.volume, fail=True)
        self.assertFalse(self.mnt.is_mount())
        self.assertEqual(devices(), self.before)

    def image(self):
        added = set(devices()[1]).difference(self.before[1])
        self.assertEqual(len(added), 1)
        mount = re.match(r"thatcrypt on (/tmp/\.veracrypt_aux_mnt-\w+) type puffs\|thatcrypt ", added.pop())
        self.assertIsNotNone(mount)
        return Path(mount.group(1)) / "volume"

    def test_image_io(self):
        # Use a sparse image to include 64-bit offsets on large enough hosts.
        large = shutil.disk_usage(self.work).free >= 5 * (1 << 30)
        self.create("--filesystem=none", "--quick", size="5G" if large else "32M")
        self.open(raw=True)
        image = self.image()
        size = image.stat().st_size
        self.assertEqual(size, self.volume.stat().st_size - 256 * 1024)
        block = bytearray(os.urandom(4096))
        with image.open("r+b", buffering=0) as stream:
            fd = stream.fileno()
            self.assertEqual(os.pwrite(fd, block, size - len(block)), len(block))
            for start, end in ((1, 6), (509, 1537), (4093, 4096)):
                patch = os.urandom(end - start)
                offset = size - len(block) + start
                self.assertEqual(os.pwrite(fd, patch, offset), len(patch))
                block[start:end] = patch
                self.assertEqual(os.pread(fd, len(patch), offset), patch)
            self.assertEqual(os.pread(fd, 1024, size - 7), block[-7:])
            self.assertEqual(os.pread(fd, 1, size + 17), b"")
            with self.assertRaises(OSError):
                os.pwrite(fd, b"overrun", size - 1)
            os.fsync(fd)
        self.close()

        device = self.open("--mount-options=ro,headerbak", raw=True)
        raw = "/dev/r" + Path(device).name
        result = subprocess.run([*SUDO, "/bin/dd", "if=" + raw, "bs=4096",
                                 f"skip={size // 4096 - 1}", "count=1"],
                                capture_output=True, check=True, timeout=30)
        self.assertEqual(result.stdout, block)
        self.close()

    def round_trip(self, filesystem):
        data = os.urandom(1 << 20)
        device = self.open()
        self.assertIn(f"{device} on {self.mnt} type {filesystem} ",
                      run("/sbin/mount"))
        path = self.mnt / "probe.bin"
        with path.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        self.close()
        encrypted = self.volume.read_bytes()
        self.assertNotIn(data[:128], encrypted)
        digest = hashlib.sha256(encrypted).digest()

        self.open("--mount-options=readonly", "--filesystem=auto", "--fs-options=rw")
        self.assertTrue(os.statvfs(self.mnt).f_flag & os.ST_RDONLY)
        self.assertEqual(path.read_bytes(), data)
        with self.assertRaises(OSError):
            (self.mnt / "write").touch()
        self.close()
        self.assertEqual(hashlib.sha256(self.volume.read_bytes()).digest(), digest)

    def check_ffs(self, version):
        self.round_trip("ffs")
        device = self.open("--mount-options=readonly", raw=True)
        raw = "/dev/r" + Path(device).name
        info = run(*SUDO, "/usr/sbin/dumpfs", "-s", raw)
        self.assertRegex(info, rf"(?m)^format\s+FFSv{version}$")
        run(*SUDO, "/sbin/fsck_ffs", "-fn", raw)
        self.close()

    def test_default_ffs1(self):
        self.create()
        self.check_ffs(1)

    def test_interactive_defaults(self):
        # Accept normal, AES, SHA-512 and FFSv1, then default PIM and no keyfile.
        answers = b"\n\n\n\n" + PASSWORD + b"\n" + PASSWORD + b"\n\n"
        output = run(self.binary, "--create", "--size=32M",
                     "--random-source=/dev/urandom", self.volume, password=answers)
        self.assertIn("FFSv1 (UFS1)", output)
        self.assertIn("FFSv2 (UFS2)", output)
        self.assertNotIn(PASSWORD.decode(), output)
        self.assertEqual(devices(), self.before)

        # Mount by path with the default PIM, no keyfiles or hidden volume.
        run(self.binary, self.volume, self.mnt, password=PASSWORD + b"\n\n\n")
        self.assertTrue(self.mnt.is_mount())
        path = self.mnt / "message"
        path.write_text("interactive creation")
        self.close()
        auth = ["--stdin", "--pim=0", "--hash=sha512", "--keyfiles="]
        self.open("--mount-options=ro", auth=auth)
        self.assertEqual(path.read_text(), "interactive creation")
        self.close()

    def test_algorithms(self):
        # Share the upstream interop matrix. Exercise actual filesystem I/O
        # and recovery from the embedded backup for every supported cascade.
        from test_byte_order_interop import ALGORITHMS, PRFS
        for i, algorithm in enumerate(ALGORITHMS):
            kdf = PRFS[i % len(PRFS)]
            filesystem = ("FFS1", "FFS2")[i % 2]
            with self.subTest(algorithm=algorithm, kdf=kdf, filesystem=filesystem):
                auth = ["--stdin", "--pim=1", "--hash=" + kdf, "--keyfiles="]
                self.volume = self.work / (algorithm + ".hc")
                self.create("--filesystem=" + filesystem, algorithm=algorithm, auth=auth)
                self.open(auth=auth)
                properties = self.vc("--volume-properties", self.volume)
                self.assertIn("Encryption Algorithm: " + algorithm + "\n", properties)
                data = os.urandom((1 << 20) + 13)
                path = self.mnt / "payload.bin"
                path.write_bytes(data)
                self.close()
                self.open("--mount-options=headerbak,ro", auth=auth)
                self.assertEqual(path.read_bytes(), data)
                self.close()
                self.volume.unlink()

    def test_relative_executable(self):
        # Exercise sudo from a build tree before installing thatcrypt.
        self.binary = "./" + os.path.relpath(self.binary)
        self.create("--filesystem=FFS2")
        self.open()
        self.close()

    @patch.dict(os.environ, LC_ALL="C", LANG="C")
    def test_utf8_paths_in_c_locale(self):
        self.volume = self.work / "Tệp 共有.hc"
        self.mnt = self.work / "điểm gắn"
        self.mnt.mkdir()
        self.create("--filesystem=FFS2")
        self.assertTrue(self.volume.is_file())
        self.open()
        self.assertIn(str(self.volume), self.vc("--list", self.mnt))
        path = self.mnt / "đã mở"
        path.write_bytes(b"test")
        self.close()
        self.open("--mount-options=ro")
        self.assertEqual(path.read_bytes(), b"test")
        self.close()

    def test_automatic_directories(self):
        self.create()
        existing = self.work / "auto1"
        existing.mkdir()
        (self.work / "auto2").symlink_to("missing")
        # Keep the entire default mount namespace inside the test directory.
        cli = [*SUDO, "/usr/bin/env", f"VERACRYPT_MOUNT_PREFIX={self.work}/auto",
               self.binary, "--non-interactive"]
        run(*cli, "--mount", *AUTH, "--protect-hidden=no", self.volume,
            password=PASSWORD)
        try:
            target = self.work / "auto3"
            self.assertTrue(target.is_mount())
            self.assertIn(str(target), run(*cli, "--list", "--slot=3"))
            self.assertEqual(target.stat().st_uid, os.geteuid())
        finally:
            run(*cli, "--unmount", self.volume)
        self.assertTrue(existing.is_dir())
        self.assertTrue((self.work / "auto2").is_symlink())
        self.assertFalse(target.exists())
        self.assertEqual(devices(), self.before)

    def test_ufs2(self):
        self.create("--filesystem=UFS2")
        self.check_ffs(2)

    def test_large_ffs(self):
        if shutil.disk_usage(self.work).free < 5 * (1 << 30):
            self.skipTest("set TMPDIR to a filesystem with at least 5 GiB free")
        offset = (1 << 32) + 16389
        data = os.urandom(131071)
        for fs in ("FFS1", "FFS2"):
            with self.subTest(filesystem=fs):
                self.create("--filesystem=" + fs, "--quick", size="5G")
                self.open()
                path = self.mnt / "sparse"
                with path.open("wb") as stream:
                    stream.seek(offset)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                self.close()
                self.open("--mount-options=ro,headerbak")
                self.assertEqual(path.stat().st_size, offset + len(data))
                with path.open("rb") as stream:
                    stream.seek(offset - 512)
                    self.assertEqual(stream.read(), bytes(512) + data)
                self.close()
                device = self.open("--mount-options=ro", raw=True)
                run(*SUDO, "/sbin/fsck_ffs", "-fn", "/dev/r" + Path(device).name)
                self.close()
                self.volume.unlink()

    def test_read_only_mount_options(self):
        self.create("--filesystem=FFS2")
        before = hashlib.sha256(self.volume.read_bytes()).digest()
        self.open("--mount-options=ro", "--fs-options=rw,noexec")
        flags = os.statvfs(self.mnt).f_flag
        required = os.ST_RDONLY | os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
        self.assertEqual(flags & required, required)
        with self.assertRaises(OSError):
            (self.mnt / "write").touch()
        self.close()
        self.assertEqual(hashlib.sha256(self.volume.read_bytes()).digest(), before)

    def test_filesystem_names(self):
        for create, mount in (("UFSv1", "FFSv1"), ("FFSv2", "UFSv2"), ("msdos", "FAT")):
            with self.subTest(create=create, mount=mount):
                self.create("--filesystem=" + create)
                self.open("--filesystem=" + mount)
                self.close()
                self.volume.unlink()

    def test_hidden_ffs2(self):
        self.create("--filesystem=none")
        hidden = b"Disposable hidden volume password"
        self.vc("--create", self.volume, "--size=16M", "--volume-type=hidden",
                "--encryption=AES", "--random-source=/dev/urandom",
                "--filesystem=FFS2", *AUTH, password=hidden)
        self.open(password=hidden)
        data = os.urandom(4096)
        path = self.mnt / "probe"
        path.write_bytes(data)
        self.close()

        self.vc("--mount", *AUTH, "--filesystem=none", "--protect-hidden=yes",
                "--protection-password=" + hidden.decode(), "--protection-pim=1",
                "--protection-keyfiles=", "--protection-hash=sha512",
                self.volume, password=PASSWORD)
        self.assertIn("Hidden Volume Protected: Yes",
                      self.vc("--volume-properties", self.volume))
        self.close()
        self.open("--mount-options=headerbak,readonly", password=hidden)
        self.assertEqual(path.read_bytes(), data)
        self.close()

    def test_change_keyfiles(self):
        keyfile = self.work / "test key"
        self.vc("--create-keyfile", keyfile, "--random-source=/dev/urandom")
        self.assertGreater(keyfile.stat().st_size, 0)
        self.assertEqual(keyfile.stat().st_mode & 0o077, 0)
        auth = ["--stdin", "--pim=1", "--hash=sha512", f"--keyfiles={keyfile}"]
        self.create("--filesystem=FFS2", auth=auth)
        self.vc("--mount", *AUTH, "--protect-hidden=no", self.volume, self.mnt,
                password=PASSWORD, fail=True)
        self.assertEqual(devices(), self.before)
        self.open(auth=auth)
        data = os.urandom(16387)
        path = self.mnt / "payload"
        path.write_bytes(data)
        self.close()

        updated = b"Replacement disposable password only"
        self.vc("--change", self.volume, *auth, "--new-keyfiles=", "--new-pim=2",
                "--new-hash=sha256", "--new-password=" + updated.decode(),
                "--random-source=/dev/urandom", password=PASSWORD)
        self.vc("--mount", *auth, "--protect-hidden=no", self.volume, self.mnt,
                password=PASSWORD, fail=True)
        self.assertEqual(devices(), self.before)
        new_auth = ["--stdin", "--pim=2", "--hash=sha256", "--keyfiles="]
        for options in ("ro", "ro,headerbak"):
            self.open("--mount-options=" + options, auth=new_auth, password=updated)
            self.assertEqual(path.read_bytes(), data)
            self.close()

    def test_header_backups(self):
        self.create("--filesystem=FFS1")
        self.open()
        path = self.mnt / "message"
        data = os.urandom(4097)
        path.write_bytes(data)
        self.close()

        backup = self.work / "header backup"
        options = ["--hash=sha512", "--random-source=/dev/urandom"]
        credentials = PASSWORD + b"\n1\n"
        run(self.binary, "--backup-headers", self.volume, *options,
            password=credentials + b"\nn\ny\n" + os.fsencode(backup))
        self.assertEqual(backup.stat().st_size, 128 * 1024)
        self.assertEqual(backup.stat().st_mode & 0o077, 0)

        # Each restore writes a fresh primary header for the same payload.
        internal = b"1\n" + credentials
        external = b"2\ny\n" + os.fsencode(backup) + b"\n" + credentials
        for answers in (internal, external):
            with self.volume.open("rb") as stream:
                header = stream.read(512)
            run(self.binary, "--restore-headers", self.volume, *options, password=answers)
            with self.volume.open("rb") as stream:
                self.assertNotEqual(stream.read(512), header)
            for mode in ("ro", "ro,headerbak"):
                self.open("--mount-options=" + mode)
                self.assertEqual(path.read_bytes(), data)
                self.close()

    def test_failed_open(self):
        self.create("--filesystem=none")
        digest = hashlib.sha256(self.volume.read_bytes()).digest()
        # First fail before creating the virtual disk, then fail after attaching it.
        self.vc("--mount", *AUTH, "--protect-hidden=no", "--filesystem=none",
                self.volume, password=b"Incorrect disposable test password", fail=True)
        self.assertEqual(devices(), self.before)
        self.vc("--mount", *AUTH, "--protect-hidden=no", "--filesystem=FFS",
                self.volume, self.mnt, password=PASSWORD, fail=True)
        self.assertEqual(devices(), self.before)
        self.assertEqual(hashlib.sha256(self.volume.read_bytes()).digest(), digest)
        self.open("--mount-options=headerbak,readonly", raw=True)
        self.close()

    def test_busy_filesystem(self):
        self.create()
        self.open()
        with (self.mnt / "busy").open("w") as stream:
            self.vc("--unmount", self.volume, fail=True)
            self.assertTrue(self.mnt.is_mount())
            self.assertIn(str(self.volume), self.vc("--list", self.volume))
            stream.write("still mounted")
        self.close()

    def test_mount_directory_alias(self):
        self.create()
        other = self.work / "second.hc"
        shutil.copyfile(self.volume, other)
        alias = self.work / "alias"
        alias.symlink_to(self.mnt)
        self.open()
        marker = self.mnt / "marker"
        marker.touch()
        mounted = devices()
        self.vc("--mount", *AUTH, "--protect-hidden=no", other, alias,
                password=PASSWORD, fail=True)
        self.assertEqual(devices(), mounted)
        self.assertTrue(marker.exists())
        self.assertIn(str(self.volume), self.vc("--list", alias))
        self.vc("--unmount", alias)
        self.assertFalse(self.mnt.is_mount())
        self.assertEqual(devices(), self.before)

    def test_covered_mount(self):
        self.create()
        self.open()
        original = self.mnt.stat().st_dev
        run(*SUDO, "/sbin/mount_tmpfs", "-s", "1M", "tmpfs", self.mnt)
        covering = self.mnt.stat().st_dev
        try:
            self.assertNotEqual(covering, original)
            self.vc("--unmount", self.volume, fail=True)
            self.assertEqual(self.mnt.stat().st_dev, covering)
        finally:
            if covering != original and self.mnt.stat().st_dev == covering:
                run(*SUDO, "/sbin/umount", self.mnt)
        self.assertEqual(self.mnt.stat().st_dev, original)
        self.close()

    def test_busy_image(self):
        self.create("--filesystem=none")
        other = self.work / "second.hc"
        shutil.copyfile(self.volume, other)
        device = self.open(raw=True)
        # The vnd is released before the last open image handle can close.
        with self.image().open("rb"):
            self.vc("--unmount", self.volume, fail=True)
            self.assertEqual(devices()[0], self.before[0])
            self.assertNotIn(device, self.vc("--list", self.volume))
            self.vc("--mount", *AUTH, "--protect-hidden=no", "--filesystem=none",
                    other, password=PASSWORD)
            other_listing = self.vc("--list", other)
            self.assertIn(device, other_listing)
        self.vc("--unmount", self.volume)
        self.assertEqual(self.vc("--list", other), other_listing)
        self.volume = other
        self.close()

    def test_container_timestamps(self):
        self.create()
        os.utime(self.volume, ns=(1670000000123456789, 1670000000987654321))
        original = self.volume.stat()
        self.open()
        renamed = self.work / "renamed.hc"
        self.volume.rename(renamed)
        self.volume.write_bytes(b"unrelated file")
        replacement = self.volume.stat()
        (self.mnt / "probe").write_bytes(os.urandom(4096))
        self.close()
        self.assertEqual(self.volume.stat().st_mtime_ns, replacement.st_mtime_ns)
        self.assertEqual(renamed.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(renamed.stat().st_atime_ns, original.st_atime_ns)

        self.volume = renamed
        self.open("--mount-options=timestamp")
        (self.mnt / "probe").unlink()
        self.close()
        self.assertNotEqual(renamed.stat().st_mtime_ns, original.st_mtime_ns)

    def test_concurrent_mounts(self):
        free = self.before[0].count("not in use")
        if free < 2:
            self.skipTest("need two free vnd devices")
        self.create("--filesystem=none")
        paths = [self.work / f"{i}.hc" for i in range(min(free, 4))]
        for path in paths:
            shutil.copyfile(self.volume, path)

        def mount(path):
            self.vc("--mount", *AUTH, "--filesystem=none", "--protect-hidden=no",
                    path, password=PASSWORD)

        with ThreadPoolExecutor(max_workers=len(paths)) as pool:
            list(pool.map(mount, paths))
        listings = [self.vc("--list", path) for path in paths]
        self.assertEqual(len({line.split(":")[0] for line in listings}), len(paths))
        self.assertEqual(len({line.split()[-2] for line in listings}), len(paths))
        if len(paths) == free:
            # An extra attachment attempt must leave existing mappings intact.
            full = devices()
            error = self.vc("--mount", *AUTH, "--filesystem=none", "--protect-hidden=no",
                            self.volume, password=PASSWORD, fail=True)
            self.assertIn("vndconfig -l", error)
            self.assertEqual(devices(), full)
        for path in paths:
            self.vc("--unmount", path)
        self.assertEqual(devices(), self.before)

    def test_favorites(self):
        if self.before[1] or self.before[0].count("not in use") < 2:
            self.skipTest("need an idle host with two free vnd devices")
        self.create("--filesystem=FFS1")
        other = self.work / "other & readonly.hc"
        target = self.work / "other mount"
        target.mkdir()
        shutil.copyfile(self.volume, other)

        config = self.work / "config" / "ThatCrypt"
        config.mkdir(parents=True)
        root = ET.Element("VeraCrypt")
        favorites = ET.SubElement(root, "favorites")
        for slot, path, directory, ro in ((5, self.volume, self.mnt, 0), (6, other, target, 1)):
            ET.SubElement(favorites, "volume", slotnumber=str(slot), mountpoint=str(directory),
                          readonly=str(ro), system="0").text = str(path)
        ET.ElementTree(root).write(config / "Favorite Volumes.xml", encoding="utf-8")
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(config.parent)):
            self.vc("--auto-mount=favorites", *AUTH, "--protect-hidden=no", password=PASSWORD)
        self.assertIn(str(self.volume), self.vc("--list", "--slot=5"))
        self.assertIn(str(other), self.vc("--list", "--slot=6"))
        self.assertTrue(self.mnt.is_mount() and target.is_mount())
        self.assertTrue(os.statvfs(target).f_flag & os.ST_RDONLY)
        (self.mnt / "writable").touch()
        self.vc("--unmount", "--slot=6")
        self.assertFalse(target.is_mount())
        self.assertTrue(self.mnt.is_mount())
        self.close()

    def test_container_alias(self):
        self.create("--filesystem=none")
        alias = self.work / "alias.hc"
        os.link(self.volume, alias)
        digest = hashlib.sha256(self.volume.read_bytes()).digest()
        self.open(raw=True)
        self.vc("--mount", *AUTH, "--protect-hidden=no", "--filesystem=none",
                alias, password=PASSWORD, fail=True)
        self.vc("--mount", *AUTH, "--protect-hidden=no", "--filesystem=none",
                "--force", alias, password=PASSWORD, fail=True)
        self.vc("--create", alias, "--force", "--size=32M", "--volume-type=normal",
                "--encryption=AES", "--filesystem=none", "--random-source=/dev/urandom",
                *AUTH, password=PASSWORD, fail=True)
        self.vc("--create-keyfile", alias, "--random-source=/dev/urandom", fail=True)
        self.close()
        self.assertEqual(hashlib.sha256(alias.read_bytes()).digest(), digest)
        # The PUFFS process must release the lock when the volume closes.
        self.volume = alias
        self.open(raw=True)
        self.close()

    def test_fat(self):
        self.create("--filesystem=FAT")
        self.round_trip("msdos")

    @unittest.skipUnless(Path("/usr/pkg/sbin/mkexfatfs").is_file(),
                         "install fuse-exfat for the exFAT device test")
    def test_exfat_device(self):
        self.create("--filesystem=exFAT")
        if not EXFAT_HELPER.is_file():
            output = self.vc("--mount", *AUTH, "--protect-hidden=no",
                             self.volume, self.mnt, password=PASSWORD, fail=True)
            self.assertIn("--filesystem=none", output)
            self.assertEqual(devices(), self.before)
        device = self.open("--mount-options=readonly", raw=True)
        run(*SUDO, "/usr/pkg/sbin/exfatfsck", "-n", device)
        self.close()

    @unittest.skipUnless(EXFAT_HELPER.is_file() and Path("/usr/pkg/sbin/mkexfatfs").is_file(),
                         "install the ThatCrypt exFAT helper and fuse-exfat")
    def test_exfat(self):
        self.create("--filesystem=exFAT")
        self.round_trip("puffs|thatcrypt-exfat")
        device = self.open("--mount-options=readonly", raw=True)
        run(*SUDO, "/usr/pkg/sbin/exfatfsck", "-n", device)
        self.close()


if __name__ == "__main__":
    if not sys.platform.startswith("netbsd"):
        sys.exit("These integration tests require NetBSD")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default="/usr/local/bin/thatcrypt")
    args = parser.parse_args()
    Console.binary = Containers.binary = args.binary.resolve(strict=True)
    unittest.main(argv=[sys.argv[0]], verbosity=2)
