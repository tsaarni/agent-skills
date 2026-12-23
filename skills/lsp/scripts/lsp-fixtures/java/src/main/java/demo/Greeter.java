package demo;

/** A Greeter says hello. The word Greeter here is not code. */
public class Greeter implements Service {
    private final String name;

    public Greeter(String name) {
        this.name = name;
    }

    @Override
    public String greet() {
        return "hello " + name + " from Greeter";
    }

    public static Greeter newGreeter(String name) {
        return new Greeter(name);
    }

    public <T> T with(java.util.function.Function<Greeter, T> f) {
        return f.apply(this);
    }
}
