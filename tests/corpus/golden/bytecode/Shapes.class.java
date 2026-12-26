static int gcd(int param_1, int param_2) {
    while (param_2 != 0) {
        int local_1 = param_1 % param_2;
        param_1 = param_2;
        param_2 = local_1;
    }
    return param_1;
}

static String classify(int param_1) {
    switch (param_1) {
    case 0:
        return "zero";
    case 1:
        return "one";
    case 2:
        return "two";
    case 3:
        return "three";
    default:
        return "many";
    }
}

static int sparse(int param_1) {
    switch (param_1) {
    case 10:
        return 1;
    case 1000:
        return 2;
    case 100000:
        return 3;
    default:
        return 0;
    }
}

Shapes(int param_1) {
    super();
    this.side = param_1;
}

int area() {
    return this.side * this.side;
}

synchronized void bump() {
    this.count++;
}

int read() {
    Throwable caught_1 = null;
    Shapes local_2 = null;
    if (caught_1 != null) {
        /* a handler; what it guards is not read */
        Throwable local_1 = caught_1;
        // the monitor of local_2 is given back here (a synchronized block)
        throw local_1;
    }
    local_2 = this;
    // the monitor of this is taken here (a synchronized block)
    int local_3 = this.count;
    // the monitor of local_2 is given back here (a synchronized block)
    return local_3;
}

static void main(String[] param_1) {
    /* an `invokedynamic` is shown by the name it asks for; what it binds to is not read */
    Shapes local_1 = new Shapes(Shapes.gcd(12, 18));
    System.out.println(Shapes.classify(local_1.area() % 5));
    System.out.println(Shapes.sparse(param_1.length));
    java.util.Objects.requireNonNull(local_1);
    Thread local_2 = new Thread(/* invokedynamic */ run(local_1));
    local_2.start();
    local_2.join();
    System.out.println(local_1.read());
}
