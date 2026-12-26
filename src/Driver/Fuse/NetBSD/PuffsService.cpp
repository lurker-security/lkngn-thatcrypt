// Released under the Apache License 2.0 (see License.txt).

#include <sys/param.h>
#include <puffs.h>
#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <unistd.h>
#include "Driver/Fuse/FuseService.h"
#include "Volume/EncryptionThreadPool.h"
#include "PuffsLoop.h"

namespace VeraCrypt
{
	namespace
	{
		struct Node
		{
			const char *Name;
			ino_t Inode;
			mode_t Mode;
			uint64 Size;
		};

		Node Root = { ".", 1, 0500, 0 };
		Node Image = { FuseService::GetVolumeImagePath() + 1, 2, 0600, 0 };
		Node Control = { FuseService::GetControlPath() + 1, 3, 0400, 65536 };
		Node Device = { FuseService::GetAuxDeviceInfoPath() + 1, 4, 0200, 65536 };
		Node *const Children[] = { &Image, &Control, &Device };

		bool Privileged (const puffs_cred *cred)
		{
			return puffs_cred_iskernel (cred) || puffs_cred_isfs (cred) || puffs_cred_isuid (cred, 0);
		}

		int Access (puffs_usermount *, puffs_cookie_t cookie, int mode, const puffs_cred *cred)
		{
			const Node &node = *static_cast <Node *> (cookie);
			if (!Privileged (cred) && (cookie == &Device || !puffs_cred_isuid (cred, FuseService::GetUserId())))
				return EACCES;
			return (mode & (PUFFS_VREAD | PUFFS_VWRITE | PUFFS_VEXEC) & ~(node.Mode >> 6)) ? EACCES : 0;
		}

		int Lookup (puffs_usermount *mount, puffs_cookie_t parent, puffs_newinfo *info, const puffs_cn *name)
		{
			if (parent != &Root)
				return ENOTDIR;
			if (Access (mount, parent, PUFFS_VEXEC, name->pcn_cred))
				return EACCES;
			for (Node *node : Children)
			{
				if (strcmp (name->pcn_name, node->Name) != 0)
					continue;
				puffs_newinfo_setcookie (info, node);
				puffs_newinfo_setvtype (info, VREG);
				puffs_newinfo_setsize (info, node->Size);
				return 0;
			}
			return ENOENT;
		}

		int GetAttr (puffs_usermount *, puffs_cookie_t cookie, vattr *attr, const puffs_cred *)
		{
			const Node &node = *static_cast <Node *> (cookie);
			*attr = {};
			attr->va_type = cookie == &Root ? VDIR : VREG;
			attr->va_nlink = cookie == &Root ? 2 : 1;
			attr->va_fileid = node.Inode;
			attr->va_mode = node.Mode;
			attr->va_uid = cookie == &Device ? 0 : FuseService::GetUserId();
			attr->va_gid = FuseService::GetGroupId();
			attr->va_size = attr->va_bytes = node.Size;
			attr->va_blocksize = 4096;
			return 0;
		}

		int SetAttr (puffs_usermount *mount, puffs_cookie_t cookie, const vattr *attr, const puffs_cred *cred)
		{
			// newfs -F sets the existing length. PUFFS also sends timestamp
			// updates with no size change before forwarding an fsync.
			if (cookie != &Image || Access (mount, cookie, PUFFS_VWRITE, cred))
				return EACCES;
			return attr->va_size == static_cast <uint64> (PUFFS_VNOVAL) || attr->va_size == Image.Size ? 0 : EINVAL;
		}

		int Read (puffs_usermount *mount, puffs_cookie_t cookie, uint8_t *data, off_t offset,
			size_t *remaining, const puffs_cred *cred, int)
		{
			if (offset < 0)
				return EINVAL;
			if (Access (mount, cookie, PUFFS_VREAD, cred))
				return EACCES;
			try
			{
				if (cookie == &Image)
					*remaining -= FuseService::ReadVolumeData (BufferPtr (data, *remaining), offset);
				else if (cookie == &Control)
				{
					shared_ptr <Buffer> info = FuseService::GetVolumeInfo();
					if (static_cast <uint64> (offset) < info->Size())
					{
						size_t n = min (*remaining, info->Size() - offset);
						memcpy (data, info->Ptr() + offset, n);
						*remaining -= n;
					}
				}
				else
					return EISDIR;
				return 0;
			}
			catch (...) { return -FuseService::ExceptionToErrorCode(); }
		}

		int Write (puffs_usermount *mount, puffs_cookie_t cookie, uint8_t *data, off_t offset,
			size_t *remaining, const puffs_cred *cred, int)
		{
			if (offset < 0)
				return EINVAL;
			if (Access (mount, cookie, PUFFS_VWRITE, cred))
				return EACCES;
			try
			{
				ConstBufferPtr buffer (data, *remaining);
				if (cookie == &Image)
					FuseService::WriteVolumeSectors (buffer, offset);
				else if (cookie == &Device && offset == 0 && *remaining <= Device.Size && !FuseService::AuxDeviceInfoReceived())
					FuseService::ReceiveAuxDeviceInfo (buffer);
				else
					return EACCES;
				*remaining = 0;
				return 0;
			}
			catch (...) { return -FuseService::ExceptionToErrorCode(); }
		}

		int Sync (puffs_usermount *, int, const puffs_cred *)
		{
			try
			{
				if (Image.Mode & S_IWUSR)
					FuseService::FlushVolume();
				return 0;
			}
			catch (...) { return -FuseService::ExceptionToErrorCode(); }
		}

		int Fsync (puffs_usermount *mount, puffs_cookie_t cookie, const puffs_cred *cred, int, off_t, off_t)
		{
			return cookie == &Image ? Sync (mount, 0, cred) : 0;
		}
	}

	void FuseService::ServePuffs (const char *path)
	{
		Image.Size = GetVolumeSize();
		if (MountedVolume->GetProtectionType() == VolumeProtection::ReadOnly)
			Image.Mode = 0400;

		// puffs_init takes ownership of the operation table.
		puffs_ops *ops = static_cast <puffs_ops *> (calloc (1, sizeof (puffs_ops)));
		if (!ops)
			throw bad_alloc();
		ops->puffs_fs_statvfs = puffs_fsnop_statvfs;
		ops->puffs_fs_sync = Sync;
		ops->puffs_fs_unmount = puffs_fsnop_unmount;
		ops->puffs_node_lookup = Lookup;
		ops->puffs_node_getattr = GetAttr;
		ops->puffs_node_setattr = SetAttr;
		ops->puffs_node_access = Access;
		ops->puffs_node_read = Read;
		ops->puffs_node_write = Write;
		ops->puffs_node_fsync = Fsync;

		// Disable page caching for decrypted data and live volume metadata.
		unsetenv ("PUFFS_COMFD");
		puffs_usermount *mount = puffs_init (ops, "thatcrypt", "thatcrypt", nullptr, PUFFS_KFLAG_NOCACHE);
		throw_sys_if (!mount);
		throw_sys_if (puffs_daemon (mount, 0, 0) == -1);
		signal (SIGINT, SIG_IGN);
		signal (SIGQUIT, SIG_IGN);
		signal (SIGTERM, SIG_IGN);
		if (puffs_mount (mount, path, MNT_NOSUID | MNT_NODEV | MNT_NOEXEC, &Root) == -1)
			_exit (1);
		EncryptionThreadPool::Start();
		int error = RunPuffsLoop (mount);
		Dismount();
		_exit (error ? 1 : 0);
	}
}
