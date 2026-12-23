package demo;

public class Use {
    public static String use() {
        Greeter g = Greeter.newGreeter("a");
        return g.greet();
    }

    public static String useWith() {
        return Greeter.newGreeter("b").with(Greeter::greet);
    }
}
