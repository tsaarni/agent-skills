package p

func (b *backend) loginA(req *Request) error {
	// ruleid: loads-credential
	c, err := b.loadCredential(req)
	if err != nil {
		return err
	}
	// ruleid: checks-expiry
	if now().After(c.ExpirationTime) {
		return errExpired
	}
	return nil
}

func (b *backend) loginB(req *Request) error {
	// ruleid: loads-credential
	c, err := b.loadCredential(req)
	_ = c
	return err
}
