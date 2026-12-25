//go:build !linux && !darwin

package history

// Without the supported ownership and no-follow checks, fail closed.
func readPrivateFile(string) ([]byte, bool) { return nil, false }
