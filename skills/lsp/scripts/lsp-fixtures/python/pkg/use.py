from pkg.greet import Greeter, new_greeter


def use() -> str:
    g: Greeter = new_greeter("a")
    return g.greet()


def other() -> int:
    greet = 1  # a local with the name of the method
    return greet
