// Released under the Apache License 2.0 (see License.txt).

#include <sys/param.h>
#include <puffs.h>
#include <cerrno>
#include <cstring>
#include <unistd.h>
#include "PuffsLoop.h"

namespace VeraCrypt
{
	static int Transfer (int fd, void *data, size_t length, bool sending)
	{
		char *p = static_cast <char *> (data);
		while (length)
		{
			ssize_t n = sending ? write (fd, p, length) : read (fd, p, length);
			if (n == -1 && errno == EINTR)
				continue;
			if (n <= 0)
				return n == 0 ? EIO : errno;
			length -= n;
			p += n;
		}
		return 0;
	}

	// All image operations complete synchronously. Use the documented manual
	// dispatcher so no kqueue filters remain on /dev/putter during unmount.
	// NetBSD 11.1 has panicked in seldestroy() during perfused teardown.
	static int Dispatch (puffs_usermount *mount, puffs_framebuf *frame)
	{
		int fd = puffs_getselectable (mount);
		size_t capacity = PUFFS_MSG_MAXSIZE;
		void *data;
		if (puffs_framebuf_getwindow (frame, 0, &data, &capacity) == -1)
			return errno;

		puffs_req *request = static_cast <puffs_req *> (data);
		const size_t header = sizeof (request->preq_pth);
		int error = Transfer (fd, data, header, false);
		if (error)
			return error;
		const uint64_t length = request->preq_pth.pth_framelen;
		if (length < sizeof (puffs_req) || length > capacity)
			return EPROTO;
		error = Transfer (fd, static_cast <char *> (data) + header, length - header, false);
		if (error)
			return error;

		puffs_cc *context;
		if (puffs_dispatch_create (mount, frame, &context) == -1)
			return errno;
		puffs_framebuf *reply = nullptr;
		if (puffs_dispatch_exec (context, &reply) != 1 || reply != frame)
			return EIO;
		if (puffs_framebuf_getwindow (reply, 0, &data, &capacity) == -1)
			return errno;
		request = static_cast <puffs_req *> (data);
		if (!PUFFSOP_WANTREPLY (request->preq_opclass))
			return 0;
		if (request->preq_buflen < sizeof (puffs_req) || request->preq_buflen > capacity)
			return EPROTO;
		request->preq_pth.pth_framelen = request->preq_buflen;
		return Transfer (fd, data, request->preq_buflen, true);
	}

	int RunPuffsLoop (puffs_usermount *mount)
	{
		puffs_framebuf *frame = puffs_framebuf_make();
		if (!frame)
			return ENOMEM;

		int error;
		do
		{
			puffs_framebuf_recycle (frame);
			error = Dispatch (mount, frame);

			// Do not retain decrypted data while waiting for the next request.
			void *data;
			size_t size = PUFFS_MSG_MAXSIZE;
			if (puffs_framebuf_getwindow (frame, 0, &data, &size) == 0)
				explicit_memset (data, 0, size);
		}
		while (!error && puffs_getstate (mount) != PUFFS_STATE_UNMOUNTED);

		puffs_framebuf_destroy (frame);
		return error;
	}
}
