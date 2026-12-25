//go:build linux || darwin

package rehearsal

import (
	"io"
	"os"
	"strings"

	"golang.org/x/sys/unix"
)

// Walk by directory descriptor, rejecting symlinks at every component.
// Never open a FIFO for a blocking read or follow a replacement symlink.
func readPrivate(path string) ([]byte, bool) {
	parent, err := unix.Open("/", unix.O_RDONLY|unix.O_CLOEXEC|unix.O_DIRECTORY, 0)
	if err != nil {
		return nil, false
	}
	defer func() { _ = unix.Close(parent) }()
	parts := strings.Split(path[1:], "/")
	for _, name := range parts[:len(parts)-1] {
		child, err := unix.Openat(parent, name, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC|unix.O_NOFOLLOW, 0)
		if err != nil {
			return nil, false
		}
		_ = unix.Close(parent)
		parent = child
		var info unix.Stat_t
		if unix.Fstat(parent, &info) != nil || (info.Uid != 0 && int(info.Uid) != os.Geteuid()) ||
			(info.Mode&0o022 != 0 && info.Mode&unix.S_ISVTX == 0) {
			return nil, false
		}
	}
	base := parts[len(parts)-1]
	var before unix.Stat_t
	if unix.Fstatat(parent, base, &before, unix.AT_SYMLINK_NOFOLLOW) != nil ||
		before.Mode&unix.S_IFMT != unix.S_IFREG || (before.Mode&0o7777 != 0o400 && before.Mode&0o7777 != 0o600) || before.Nlink != 1 ||
		(before.Uid != 0 && int(before.Uid) != os.Geteuid()) || before.Size <= 0 || before.Size > maxBytes {
		return nil, false
	}
	fd, err := unix.Openat(parent, base, unix.O_RDONLY|unix.O_CLOEXEC|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, false
	}
	file := os.NewFile(uintptr(fd), "rehearsal-status")
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() != before.Size {
		return nil, false
	}
	unchanged := func() bool {
		var st unix.Stat_t
		return unix.Fstat(fd, &st) == nil && st.Ino == before.Ino && st.Dev == before.Dev &&
			st.Uid == before.Uid && st.Mode == before.Mode && st.Nlink == 1 && st.Size == before.Size &&
			st.Mtim == before.Mtim && st.Ctim == before.Ctim
	}
	if !unchanged() {
		return nil, false
	}
	raw, err := io.ReadAll(io.LimitReader(file, maxBytes+1))
	if err != nil || int64(len(raw)) != before.Size || !unchanged() {
		return nil, false
	}
	final, err := os.Lstat(path)
	if err != nil || !os.SameFile(info, final) || final.Size() != info.Size() ||
		final.Mode() != info.Mode() || !final.ModTime().Equal(info.ModTime()) {
		return nil, false
	}
	return raw, true
}
