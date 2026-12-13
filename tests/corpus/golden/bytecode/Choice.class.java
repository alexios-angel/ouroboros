Choice() {
    super();
}

static int larger(int local_0, int local_1) {
    int kept_0 = 0;
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            if (local_0 <= local_1) { block = 2; continue; }
            block = 1; continue;
        case 1:
            kept_0 = local_0;
            block = 3; continue;
        case 2:
            kept_0 = local_1;
            block = 3; continue;
        case 3:
            return Math.abs(kept_0);
        }
    }
}

// an `invokedynamic` is shown by the name it asks for; what it binds to is not read
static String sign(int local_0) {
    String kept_0 = null;
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            if (local_0 >= 0) { block = 2; continue; }
            block = 1; continue;
        case 1:
            kept_0 = "negative";
            block = 5; continue;
        case 2:
            if (local_0 != 0) { block = 4; continue; }
            block = 3; continue;
        case 3:
            kept_0 = "zero";
            block = 5; continue;
        case 4:
            kept_0 = "positive";
            block = 5; continue;
        case 5:
            return /* invokedynamic */ makeConcatWithConstants(kept_0);
        }
    }
}

static boolean both(int local_0, int local_1) {
    int kept_0 = 0;
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            if (local_0 <= 0) { block = 3; continue; }
            block = 1; continue;
        case 1:
            if (local_1 <= 0) { block = 3; continue; }
            block = 2; continue;
        case 2:
            kept_0 = 1;
            block = 4; continue;
        case 3:
            kept_0 = 0;
            block = 4; continue;
        case 4:
            return kept_0;
        }
    }
}

static long total(int[] local_0) {
    long local_1 = 0L;
    Object local_3 = null;
    int local_4 = 0;
    int local_5 = 0;
    int local_6 = 0;
    long kept_0 = 0L;
    long kept_1 = 0L;
    int block = 0;  // not structured yet: the blocks run by number
    while (true) {
        switch (block) {
        case 0:
            local_1 = 0L;
            local_3 = local_0;
            local_4 = local_3.length;
            local_5 = 0;
            block = 1; continue;
        case 1:
            if (local_5 >= local_4) { block = 6; continue; }
            block = 2; continue;
        case 2:
            local_6 = local_3[local_5];
            kept_0 = local_1;
            if (local_6 <= 0) { block = 4; continue; }
            block = 3; continue;
        case 3:
            kept_1 = (long) local_6;
            block = 5; continue;
        case 4:
            kept_1 = (long) (-local_6);
            block = 5; continue;
        case 5:
            local_1 = kept_0 + kept_1;
            local_5 += 1;
            block = 1; continue;
        case 6:
            return local_1;
        }
    }
}

static void main(String[] local_0) {
    System.out.println(Choice.larger(3, -7));
    System.out.println(Choice.sign(local_0.length));
    System.out.println(Choice.both(1, 2));
    java.io.PrintStream value_0 = System.out;
    int[] value_1 = new int[3];
    value_1[0] = 1;
    value_1[1] = -2;
    value_1[2] = 3;
    value_0.println(Choice.total(value_1));
}
