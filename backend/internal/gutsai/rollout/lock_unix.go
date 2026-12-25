//go:build linux || darwin

package rollout

import (
	"errors"
	"os"
	"syscall"
)

func tryLock(dir *os.File) error {
	err := syscall.Flock(int(dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
	if errors.Is(err, syscall.EWOULDBLOCK) {
		return ErrBusy
	}
	if err != nil {
		return ErrState
	}
	return nil
}

func private(info os.FileInfo, dir bool) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(st.Uid) != os.Geteuid() {
		return false
	}
	if dir {
		return info.Mode().Perm() == 0o700
	}
	return st.Nlink == 1 && info.Mode().Perm() == 0o600
}
