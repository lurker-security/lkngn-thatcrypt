/*
 NetBSD console backend for VeraCrypt.
 Released under the Apache License 2.0 (see License.txt).
*/

#include <sys/types.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <dev/vndvar.h>
#include <fcntl.h>
#include <unistd.h>
#include <util.h>
#include "Core/Unix/CoreUnix.h"
#include "Core/Unix/CoreServiceProxy.h"
#include "Driver/Fuse/FuseService.h"
#include "Platform/SystemLog.h"
#include "Platform/Unix/Process.h"

namespace VeraCrypt
{
	class CoreNetBSD : public CoreUnix
	{
	public:
		// File containers only. Do not probe raw host disks for volumes.
		HostDeviceList GetHostDevices (bool pathListOnly) const override { return HostDeviceList(); }
		bool IsMountPointAvailable (const DirectoryPath &mountPoint) const override;
		shared_ptr <VolumeInfo> MountVolume (MountOptions &options) override;
		shared_ptr <VolumeInfo> DismountVolume (shared_ptr <VolumeInfo> volume, bool ignoreOpenFiles, bool syncVolumeInfo) override;

	protected:
		MountedFilesystemList GetMountedFilesystems (const DevicePath &device, const DirectoryPath &mountPoint) const override;
		DevicePath MountAuxVolumeImage (const DirectoryPath &auxMountPoint, const MountOptions &options) const override;
		void MountFilesystem (const DevicePath &device, const DirectoryPath &mountPoint, const string &type, bool readOnly,
			const string &options, bool internalMountOnly = false) const override;
		void DismountNativeVolume (shared_ptr <VolumeInfo> volume) const override;
		void UpdateMountedVolumeInfo (shared_ptr <VolumeInfo> volume) const override;
	};

	static char RawPartition ()
	{
		int partition = getrawpartition();
		throw_sys_if (partition < 0);
		return 'a' + partition;
	}

	static bool IsVnd (const string &path, char partition)
	{
		const string prefix = "/dev/vnd";
		return path.compare (0, prefix.size(), prefix) == 0 && path.size() > prefix.size() + 1
			&& path.back() == partition && path.find_first_not_of ("0123456789", prefix.size()) == path.size() - 1;
	}

	static string RawVnd (const string &device)
	{
		if (!IsVnd (device, RawPartition()))
			throw ParameterIncorrect (SRC_POS);
		return "/dev/r" + device.substr (5);
	}

	static DevicePath AttachVnd (const string &image, bool readOnly)
	{
		const char partition = RawPartition();
		FilePathList nodes = Directory::GetFilePaths ("/dev", false);
		foreach_ref (const FilePath &node, nodes)
		{
			if (!IsVnd (node, partition) || !node.IsBlockDevice())
				continue;

			string raw = RawVnd (node);
			int fd = open (raw.c_str(), O_RDWR | O_CLOEXEC | O_NOFOLLOW);
			if (fd == -1 && (errno == ENXIO || errno == ENOENT || errno == EBUSY))
				continue;
			throw_sys_sub_if (fd == -1, raw);
			finally_do_arg (int, fd, { close (finally_arg); });

			// PUFFS implements read/write, not block mapping. VNDIOCSET
			// atomically claims this unit even if several mounts race.
			struct vnd_ioctl config = {};
			config.vnd_file = const_cast <char *> (image.c_str());
			config.vnd_flags = VNDIOF_FILEIO | (readOnly ? VNDIOF_READONLY : 0);
			if (ioctl (fd, VNDIOCSET, &config) == 0)
				return node;
			if (errno != EBUSY)
				throw SystemException (SRC_POS, raw);
		}
		errno = EBUSY;
		throw SystemException (SRC_POS, L"No free NetBSD vnd device. Check vndconfig -l and close an unused volume.");
	}

	// vnd numbers can be reused. Compare the kernel's backing file identity
	// with this instance's PUFFS vnode before using or detaching the device.
	static bool CheckVnd (const DevicePath &device, const DirectoryPath &auxMountPoint, bool detach)
	{
		const string image = string (auxMountPoint) + FuseService::GetVolumeImagePath();
		struct stat st;
		throw_sys_sub_if (stat (image.c_str(), &st) == -1, image);
		string raw = RawVnd (device);
		int fd = open (raw.c_str(), (detach ? O_RDWR : O_RDONLY) | O_CLOEXEC | O_NOFOLLOW);
		throw_sys_sub_if (fd == -1, raw);
		finally_do_arg (int, fd, { close (finally_arg); });

		struct vnd_user info = {};
		info.vnu_unit = -1;
		throw_sys_sub_if (ioctl (fd, VNDIOCGET, &info) == -1, raw);
		if (info.vnu_dev != st.st_dev || info.vnu_ino != st.st_ino)
			return false;

		if (detach)
		{
			struct vnd_ioctl config = {};
			throw_sys_sub_if (ioctl (fd, VNDIOCCLR, &config) == -1, raw);
		}
		return true;
	}

	static void DetachVnd (const DevicePath &device, const DirectoryPath &auxMountPoint)
	{
		CheckVnd (device, auxMountPoint, true);
		// An open image can keep PUFFS busy after the vnd is released.
		// Unprivileged --list callers cannot verify a reused unit via ioctl.
		try { FuseService::SendAuxDeviceInfo (auxMountPoint, DevicePath()); }
		catch (exception &e)
		{
			// Older services accept only one update. Still unmount the image.
			SystemLog::WriteException (e);
		}
	}

	MountedFilesystemList CoreNetBSD::GetMountedFilesystems (const DevicePath &device, const DirectoryPath &mountPoint) const
	{
		static Mutex mutex;
		ScopeLock lock (mutex);
		struct statvfs *mounts;
		int count = getmntinfo (&mounts, MNT_NOWAIT);
		throw_sys_if (count == 0);

		MountedFilesystemList result;
		for (int i = 0; i < count; ++i)
		{
			const struct statvfs &entry = mounts[i];
			make_shared_auto (MountedFilesystem, fs);
			fs->Owner = entry.f_owner;
			fs->Device = entry.f_mntfromname;
			fs->MountPoint = entry.f_mntonname;
			fs->Type = entry.f_fstypename;
			if ((device.IsEmpty() || device == fs->Device) && (mountPoint.IsEmpty() || mountPoint == fs->MountPoint))
				result.push_back (fs);
		}
		return result;
	}

	bool CoreNetBSD::IsMountPointAvailable (const DirectoryPath &mountPoint) const
	{
		// Automatic directories are removed on close. Skip existing paths,
		// including empty directories and dangling links, during slot selection.
		if (GetDefaultMountPointSlot (mountPoint) != 0)
		{
			struct stat st;
			return lstat (string (mountPoint).c_str(), &st) == -1 && errno == ENOENT;
		}
		return CoreUnix::IsMountPointAvailable (mountPoint);
	}

	static string DetectFilesystem (const DevicePath &device)
	{
		File file;
		file.Open (device);
		Buffer boot (512);
		file.ReadCompleteBuffer (boot);
		const uint8 *b = boot.Ptr();
		if (b[510] == 0x55 && b[511] == 0xaa)
		{
			if (memcmp (b + 3, "EXFAT   ", 8) == 0)
				return "exfat";
			if (memcmp (b + 54, "FAT", 3) == 0 || memcmp (b + 82, "FAT32", 5) == 0)
				return "msdos";
		}
		return "ffs";
	}

	// Only launch the dedicated synchronous PUFFS helper. Check the entire
	// installation path before executing it with elevated privileges.
	static bool TrustedExfatHelper (const string &path)
	{
		if (path.empty() || path[0] != '/')
			return false;
		struct stat st;
		for (size_t i = 1; i < path.size(); ++i)
		{
			if (path[i] == '/' && (lstat (path.substr (0, i).c_str(), &st) < 0 || !S_ISDIR (st.st_mode)
				|| st.st_uid != 0 || (st.st_mode & (S_IWGRP | S_IWOTH))))
				return false;
		}
		return lstat (path.c_str(), &st) == 0 && S_ISREG (st.st_mode) && st.st_uid == 0
			&& (st.st_mode & S_IXUSR) && !(st.st_mode & (S_IWGRP | S_IWOTH));
	}

	void CoreNetBSD::MountFilesystem (const DevicePath &device, const DirectoryPath &mountPoint, const string &type,
		bool readOnly, const string &options, bool internalMountOnly) const
	{
		const string fs = type.empty() ? DetectFilesystem (device) : type;
		if (fs == "exfat")
		{
			if (!TrustedExfatHelper (TC_EXFAT_HELPER))
			{
				errno = EOPNOTSUPP;
				throw SystemException (SRC_POS, "Install " TC_EXFAT_HELPER " as root or use --filesystem=none for exFAT device access.");
			}
			if (!GetMountedFilesystems (DevicePath(), mountPoint).empty())
				throw MountPointUnavailable (SRC_POS);
			if (!options.empty() && options != "ro" && options != "rw")
				throw ParameterIncorrect (SRC_POS);
			stringstream args;
			args << (readOnly || options == "ro" ? "ro" : "rw") << ",uid=" << GetRealUserId()
				<< ",gid=" << GetRealGroupId() << ",umask=077";
			Process::Execute (TC_EXFAT_HELPER, { "-o", args.str(), device, mountPoint });
			MountedFilesystemList mounts = GetMountedFilesystems (device, DirectoryPath());
			if (mounts.empty() || mounts.front()->Type != "puffs|thatcrypt-exfat")
				throw MountPointUnavailable (SRC_POS);
			return;
		}
		if (fs != "ffs" && fs != "msdos")
			throw ParameterIncorrect (SRC_POS);

		// NetBSD mount uses the last conflicting option. CoreUnix normally
		// prepends ro, which would let --fs-options=rw override it.
		string flags = options.empty() ? "" : options + ",";
		flags += "nodev,nosuid";
		if (readOnly)
			flags += ",ro";
		CoreUnix::MountFilesystem (device, mountPoint, fs, false, flags);
	}

	DevicePath CoreNetBSD::MountAuxVolumeImage (const DirectoryPath &auxMountPoint, const MountOptions &options) const
	{
		bool readOnly = options.Protection == VolumeProtection::ReadOnly;
		DevicePath device = AttachVnd (string (auxMountPoint) + FuseService::GetVolumeImagePath(), readOnly);
		try
		{
			// DismountNativeVolume handles the verified vnd. Leave the
			// generic Unix loop device empty.
			FuseService::SendAuxDeviceInfo (auxMountPoint, device, DevicePath());
			if (!options.NoFilesystem && options.MountPoint && !options.MountPoint->IsEmpty())
				MountFilesystem (device, *options.MountPoint, StringConverter::ToSingle (options.FilesystemType),
					readOnly, StringConverter::ToSingle (options.FilesystemOptions));
		}
		catch (...)
		{
			DetachVnd (device, auxMountPoint);
			throw;
		}
		return device;
	}

	void CoreNetBSD::UpdateMountedVolumeInfo (shared_ptr <VolumeInfo> volume) const
	{
		if (HasAdminPrivileges() && !volume->VirtualDevice.IsEmpty()
			&& !CheckVnd (volume->VirtualDevice, volume->AuxMountPoint, false))
			volume->VirtualDevice = DevicePath();
	}

	void CoreNetBSD::DismountNativeVolume (shared_ptr <VolumeInfo> volume) const
	{
		if (!volume->VirtualDevice.IsEmpty())
			DetachVnd (volume->VirtualDevice, volume->AuxMountPoint);
	}

	// Serialize slot selection through publication of the vnd, and keep
	// unmounts from acting on a partially initialized instance. A process
	// record lock is not inherited by the forked PUFFS server.
	class MountLock
	{
	public:
		MountLock ()
		{
			const char *path = "/var/run/thatcrypt.lock";
			Fd = open (path, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
			throw_sys_sub_if (Fd == -1, path);
			while (lockf (Fd, F_LOCK, 0) == -1)
			{
				if (errno == EINTR)
					continue;
				SystemException error (SRC_POS, path);
				close (Fd);
				throw error;
			}
		}
		~MountLock () { close (Fd); }
		MountLock (const MountLock &) = delete;
		MountLock &operator= (const MountLock &) = delete;

	private:
		int Fd;
	};

	shared_ptr <VolumeInfo> CoreNetBSD::MountVolume (MountOptions &options)
	{
		MountLock lock;
		// Two vnd instances would independently cache the same filesystem.
		// Never bypass the backing file lock, even through a different name.
		options.SharedAccessAllowed = false;
		return CoreUnix::MountVolume (options);
	}

	shared_ptr <VolumeInfo> CoreNetBSD::DismountVolume (shared_ptr <VolumeInfo> volume, bool ignoreOpenFiles, bool syncVolumeInfo)
	{
		MountLock lock;
		shared_ptr <VolumeInfo> current = GetMountedVolume (volume->Path);
		if (!current || current->SerialInstanceNumber != volume->SerialInstanceNumber)
			throw ParameterIncorrect (SRC_POS);
		if (!current->MountPoint.IsEmpty())
		{
			// An external mount may have covered the original filesystem.
			// umount by path would otherwise act on the topmost one.
			struct statvfs fs;
			const string target = current->MountPoint;
			throw_sys_sub_if (statvfs (target.c_str(), &fs) == -1, target);
			if (target != fs.f_mntonname || string (current->VirtualDevice) != fs.f_mntfromname)
				throw MountPointUnavailable (SRC_POS);
		}
		return CoreUnix::DismountVolume (current, ignoreOpenFiles, syncVolumeInfo);
	}

	unique_ptr <CoreBase> Core (new CoreServiceProxy <CoreNetBSD>);
	unique_ptr <CoreBase> CoreDirect (new CoreNetBSD);
}
