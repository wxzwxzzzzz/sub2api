//go:build !linux && !darwin

package rehearsal

// Do not use a less restrictive filesystem policy on other platforms.
func readPrivate(string) ([]byte, bool) { return nil, false }
