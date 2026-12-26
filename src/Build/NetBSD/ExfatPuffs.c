// NetBSD glue for the optional standalone exfat 1.4.0 mount helper.
// Released under the Apache License 2.0 (see License.txt).

#include <sys/param.h>
#include <puffs.h>
#include <unistd.h>
#undef MIN
#undef MAX
#include <exfat.h>

extern struct exfat ef;

struct puffs_usermount *__real_puffs_init (struct puffs_ops *, const char *, const char *, void *, uint32_t);
int __real_puffs_mount (struct puffs_usermount *, const char *, int, void *);

// Base ReFUSE ignores sync and does not register a vnode fsync operation.
// Flush the directory entries and allocation bitmap before the disk.
static int sync_exfat (struct puffs_usermount *mount, int mode, const struct puffs_cred *cred)
{
	if (ef.ro)
		return 0;

	int error = exfat_flush_nodes (&ef);
	if (!error)
		error = exfat_flush (&ef);
	if (!error)
		error = exfat_fsync (ef.dev);
	return error < 0 ? -error : error;
}

static int fsync_exfat (struct puffs_usermount *mount, puffs_cookie_t node,
	const struct puffs_cred *cred, int flags, off_t start, off_t end)
{
	return sync_exfat (mount, 0, cred);
}

struct puffs_usermount *__wrap_puffs_init (struct puffs_ops *ops, const char *from,
	const char *device, void *priv, uint32_t flags)
{
	ops->puffs_fs_sync = sync_exfat;
	ops->puffs_node_fsync = fsync_exfat;
	// ReFUSE uses /dev/puffs as the source and the device as its type.
	// Publish the actual vnd so ThatCrypt can find its mount point.
	return __real_puffs_init (ops, device, "thatcrypt-exfat", priv, flags);
}

int __wrap_puffs_mount (struct puffs_usermount *mount, const char *path, int flags, void *root)
{
	unsetenv ("PUFFS_COMFD");
	flags |= MNT_NOEXEC | MNT_NODEV | MNT_NOSUID;
	if (ef.ro)
		flags |= MNT_RDONLY;
	return __real_puffs_mount (mount, path, flags, root);
}
