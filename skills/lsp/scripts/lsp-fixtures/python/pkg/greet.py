class Greeter:
    """A Greeter says hello. The word Greeter here is not code."""

    def __init__(self, name: str) -> None:
        self.name = name

    def greet(self) -> str:
        return f"hello {self.name} from Greeter"


def new_greeter(name: str) -> Greeter:
    return Greeter(name)
