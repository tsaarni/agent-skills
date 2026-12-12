package p

func merge(m map[string]*Perm, rules []*Perm) {
	for _, r := range rules {
		cur, ok := m[r.Path]
		// ruleid: insert-branch
		if !ok {
			c := r.Clone()
			// ruleid: field-set
			c.Approval, _ = r.Approval.Clone()
			m[r.Path] = c
			continue
		}
		// ruleid: field-set
		cur.Caps = cur.Caps | r.Caps
		// ruleid: field-set
		cur.MaxTTL = min(cur.MaxTTL, r.MaxTTL)
	}
}
