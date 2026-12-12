package p
func h(w W, r R) {
	// ruleid: respond-without-return
	if r.Invalid {
		respondError(w, 400, errInvalid)
	}
	// ok: respond-without-return
	if r.Invalid {
		respondError(w, 400, errInvalid)
		return
	}
	process(r)
}
func g(w W, v []string) (string, bool) {
	// ok: respond-without-return
	if len(v) > 1 {
		respondError(w, 400, errMany)
		return "", false
	}
	return v[0], true
}
