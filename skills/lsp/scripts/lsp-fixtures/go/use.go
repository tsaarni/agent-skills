package fixture

func Use() string {
	g := NewGreeter("a")
	return g.Greet()
}
