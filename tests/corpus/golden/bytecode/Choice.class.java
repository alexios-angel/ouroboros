Choice() {
    super();
}

static int larger(int param_1, int param_2) {
    return Math.abs(param_1 <= param_2 ? param_2 : param_1);
}

static String sign(int param_1) {
    /* an `invokedynamic` is shown by the name it asks for; what it binds to is not read */
    String local_1;
    if (param_1 < 0) {
        local_1 = "negative";
    } else if (param_1 != 0) {
        local_1 = "positive";
    } else {
        local_1 = "zero";
    }
    return /* invokedynamic */ makeConcatWithConstants(local_1);
}

static boolean both(int param_1, int param_2) {
    return param_1 > 0 && param_2 > 0;
}

static long total(int[] param_1) {
    long local_1 = 0L;
    int local_2 = param_1.length;
    for (int local_3 = 0; local_3 < local_2; local_3++) {
        int local_4 = param_1[local_3];
        local_1 += local_4 <= 0 ? (long) -local_4 : (long) local_4;
    }
    return local_1;
}

static void main(String[] param_1) {
    System.out.println(Choice.larger(3, -7));
    System.out.println(Choice.sign(param_1.length));
    System.out.println(Choice.both(1, 2));
    java.io.PrintStream local_1 = System.out;
    int[] local_2 = new int[3];
    local_2[0] = 1;
    local_2[1] = -2;
    local_2[2] = 3;
    local_1.println(Choice.total(local_2));
}
