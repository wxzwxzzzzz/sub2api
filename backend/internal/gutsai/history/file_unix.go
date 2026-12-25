//go:build linux || darwin

package history

import (
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

func privateFile(info os.FileInfo) bool {
	stat, ok := info.Sys().(*syscall.Stat_t)
	return ok && stat.Nlink == 1 && (stat.Uid == 0 || int(stat.Uid) == os.Geteuid()) &&
		(info.Mode() == 0o400 || info.Mode() == 0o600) && info.Size() > 0 && info.Size() <= maxFileBytes
}

func readPrivateFile(path string) ([]byte, bool) {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || strings.HasPrefix(path, "//") {
		return nil, false
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil || resolved != path {
		return nil, false
	}
	before, err := os.Lstat(path)
	if err != nil || !privateFile(before) {
		return nil, false
	}
	// Avoid blocking on a swapped FIFO and refuse a last-component symlink.
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, false
	}
	defer func() { _ = f.Close() }()
	open, err := f.Stat()
	if err != nil || !privateFile(open) || !os.SameFile(before, open) {
		return nil, false
	}
	data, err := io.ReadAll(io.LimitReader(f, maxFileBytes+1))
	if err != nil || int64(len(data)) != open.Size() {
		return nil, false
	}
	after, err := f.Stat()
	if err != nil || !privateFile(after) || after.Size() != open.Size() ||
		!open.ModTime().Equal(after.ModTime()) {
		return nil, false
	}
	// Re-check the operator path after reading. Never serve an inode that
	// was replaced or reached through a newly introduced symlink.
	resolved, err = filepath.EvalSymlinks(path)
	if err != nil || resolved != path {
		return nil, false
	}
	current, err := os.Lstat(path)
	return data, err == nil && privateFile(current) && os.SameFile(after, current)
}
