package fixture

import "fmt"

// Greeter says hello. The word Greeter in this comment is not code.
type Greeter struct {
	Name string
}

// Greet returns the greeting.
func (g *Greeter) Greet() string {
	return fmt.Sprintf("hello %s from Greeter", g.Name)
}

func NewGreeter(name string) *Greeter {
	return &Greeter{Name: name}
}
