// Released under the Apache License 2.0 (see License.txt).

#include <cerrno>
#include "PuffsLoop.h"

// Bind only the standalone helper's static ReFUSE calls to this loop.
extern "C" int __wrap_puffs_mainloop (puffs_usermount *mount)
{
	int error = VeraCrypt::RunPuffsLoop (mount);
	if (!error)
		return 0;
	errno = error;
	return -1;
}
