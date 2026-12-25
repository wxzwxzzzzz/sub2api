//go:build !linux && !darwin

package rollout

import "os"

// Fail closed on platforms without a reviewed process lock and file mode check.
func tryLock(*os.File) error         { return ErrState }
func private(os.FileInfo, bool) bool { return false }
