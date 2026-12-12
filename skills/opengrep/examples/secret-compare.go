package p
func f(req R, entry E) bool {
	// ok: secret-compare
	if entry.APIKey == "" {
		return false
	}
	// ok: secret-compare
	if subtle.ConstantTimeCompare([]byte(entry.APIKey), []byte(req.APIKey)) == 1 {
		return true
	}
	// ruleid: secret-compare
	return entry.ResetToken == req.Token
}
