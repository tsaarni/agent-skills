package p
func f(a, b, x, y string) error {
	// ruleid: mismatch-and-deny
	if a != x && b != y {
		return nil, errDenied
	}
	// ok: mismatch-and-deny
	if a != x || b != y {
		return nil, errDenied
	}
	return nil
}
