static int gcd(int local_0, int local_1) {
    int local_2 = 0;
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            if (local_1 == 0) { block = 2; continue; }
            block = 1; continue;
        case 1:
            local_2 = local_0 % local_1;
            local_0 = local_1;
            local_1 = local_2;
            block = 0; continue;
        case 2:
            return local_0;
        }
    }
}

static String classify(int local_0) {
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            switch (local_0) {
            case 0: block = 1; continue;
            case 1: block = 2; continue;
            case 2: block = 3; continue;
            case 3: block = 4; continue;
            default: block = 5; continue;
            }
        case 1:
            return "zero";
        case 2:
            return "one";
        case 3:
            return "two";
        case 4:
            return "three";
        case 5:
            return "many";
        }
    }
}

static int sparse(int local_0) {
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            switch (local_0) {
            case 10: block = 1; continue;
            case 1000: block = 2; continue;
            case 100000: block = 3; continue;
            default: block = 4; continue;
            }
        case 1:
            return 1;
        case 2:
            return 2;
        case 3:
            return 3;
        case 4:
            return 0;
        }
    }
}

Shapes(int local_1) {
    super();
    this.side = local_1;
}

int area() {
    return this.side * this.side;
}

synchronized void bump() {
    this.count = this.count + 1;
}

int read() {
    Object local_1 = null;
    Throwable local_2 = null;
    Throwable caught = null;
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            local_1 = this;
            // the monitor of this is taken here (a synchronized block)
            int value_0 = this.count;
            // the monitor of local_1 is given back here (a synchronized block)
            return value_0;
        case 1:  // a handler; what it guards is not read
            local_2 = caught;
            // the monitor of local_1 is given back here (a synchronized block)
            throw local_2;
        }
    }
}

// an `invokedynamic` is shown by the name it asks for; what it binds to is not read
static void main(String[] local_0) {
    Shapes local_1 = null;
    Thread local_2 = null;
    local_1 = new Shapes(Shapes.gcd(12, 18));
    System.out.println(Shapes.classify(local_1.area() % 5));
    System.out.println(Shapes.sparse(local_0.length));
    java.util.Objects.requireNonNull(local_1);
    local_2 = new Thread(/* invokedynamic */ run(local_1));
    local_2.start();
    local_2.join();
    System.out.println(local_1.read());
}
