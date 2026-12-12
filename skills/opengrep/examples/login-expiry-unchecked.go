package p
func (b *backend) pathLoginBad(ctx C, req *Request) (*Response, error) {
	// ruleid: login-expiry-unchecked
	entry, err := b.loadCredential(ctx, req)
	if err != nil {
		return nil, err
	}
	return resp(entry), nil
}
func (b *backend) pathLoginGood(ctx C, req *Request) (*Response, error) {
	// ok: login-expiry-unchecked
	// ruleid: login-expiry-checked
	entry, err := b.loadCredential(ctx, req)
	if err != nil {
		return nil, err
	}
	if !entry.ExpirationTime.IsZero() && time.Now().After(entry.ExpirationTime) {
		return nil, errExpired
	}
	return resp(entry), nil
}
func (b *backend) pathLoginNested(ctx C, req *Request) (*Response, error) {
	// ok: login-expiry-unchecked
	// ruleid: login-expiry-checked
	entry, err := b.loadCredential(ctx, req)
	if err == nil {
		if time.Now().After(entry.ExpirationTime) {
			return nil, errExpired
		}
	}
	return resp(entry), nil
}
