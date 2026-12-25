/* The ways of a puzzle: the state is in globals, tests do the work, and what could stand
   side by side stands one in the other. */
int printf(const char *format, ...);
int puts(const char *text);

const char *left = "to be, or not to be?\nthat is 2 * 50 * 9.\n";
int e, n, j, o, y, g, h;
unsigned char small;
int table[8];

/* The next letter of the text, or -1 at its end. */
int next(void) {
    return *left ? *left++ : -1;
}

/* Every value goes through a global. */
int counted(int turns) {
    o++;
    while (turns-- && (n = next() + 1)) {
        n > 40 && n < 60 ? o = n == 50 : o || (o = ++j);
        e += n == 11;
        y++;
    }
    j += !o && y;
    printf("%8d%8d%8d\n", e ^ n, j, y);
    return n;
}

/* What was just stored is asked for again. */
int put(int a) {
    int k = a * 3 + 1;
    j = k;
    k > 10 && puts("more than ten");
    small = a * 7;
    if (small == 21)
        puts("three");
    table[2] = a + j;
    e = table[2] + 1;
    return table[2] * 2 + k;
}

/* A choice in a choice is a row of them. */
int grade(int a) {
    int x = a > 90 ? g + 5 : a > 80 ? 4 : a > 70 ? 3 : 0;
    g += x;
    return x < 1 ? -1 : x > 4 ? 1 : 0;
}

/* So is one in the first arm of another, with the arms the other way round. */
int within(int a, int b) {
    int x;
    if (a) {
        if (b > 3) {
            puts("deep");
            x = b;
        } else {
            puts("low");
            x = 1;
        }
    } else {
        puts("none");
        x = 9;
        g++;
    }
    return x + g;
}

/* A test inside a test, and what both arms end with. */
int both(int a, int b) {
    int x;
    if (a > 0) {
        x = b * 2;
        if (x > 5) {
            puts("both");
            g += x;
        }
    }
    if (a > b) {
        printf("%d\n", a);
        g = a;
        h++;
    } else {
        puts("less");
        g = a;
        h++;
    }
    return g;
}

/* One test is asked twice, and one the other way round. */
int again(int a, int b) {
    if (a > b) {
        g += a;
        h = g * 3;
    }
    if (a <= b) {
        puts("not more");
        h++;
    }
    if (g == 7) {
        g++;
        puts("seven");
    }
    if (g != 7)
        puts("now other");
    return g + h;
}

/* What a variable is unless a test says otherwise. */
int unless(int a, int b) {
    int x, y;
    if (a > 3) {
        x = b * 2;
        y = next();
    } else {
        x = 7;
        y = b;
    }
    if (b > x)
        h = y;
    if (a == 1) {
        puts("one");
        x = b;
    } else {
        x = b > 3 ? 8 : 9;
    }
    return x + y;
}

/* Which number a value is. */
int word(int c, signed char d) {
    int x = 0;
    if (c == 'a') {
        puts("a");
        x = 1;
    } else if (c == 'b' || c == 'c') {
        puts("b or c");
    } else if (c == -5) {
        x = 5;
        g++;
    } else {
        puts("other");
        h--;
    }
    if (d == 7) {
        puts("seven");
        return 2;
    }
    if (d == 8) {
        g++;
        return 3;
    }
    if (d == 9)
        puts("nine");
    return x;
}

/* The arms of a loop's row go on, leave or fall to its end. */
int leaves(int turns) {
    int c, s = 0;
    while (turns-- > 0) {
        c = next();
        if (c < 0)
            break;
        if (c == 'q')
            break;
        else if (c == 't')
            s += 3;
        else if (c == 'o') {
            if (s > 4)
                continue;
            s *= 2;
        } else if (c == ' ')
            s--;
        else
            s += 100;
        g += s;
    }
    return s;
}

/* Most of the work stands in the second arm. */
int summed(int *v, int count) {
    int i, k, s = 0;
    for (i = 0; i < count; i++) {
        if (v[i] <= 0) {
            s--;
        } else {
            for (k = 0; k < v[i]; k++)
                if (k & 1)
                    s += k;
            g += s;
        }
    }
    return s;
}

int main(void) {
    static int v[] = {3, -1, 6, 0, 9};
    int i, k;
    for (i = 0; i < 6; i++) {
        printf("%d\n", put(i));
        printf("%d\n", counted(i));
        printf("%d %d %d %d %d\n", e, n, j, o, y);
    }
    for (i = -2; i < 4; i++)
        for (k = -1; k < 5; k++) {
            printf("%d ", grade(i * 10 + k * 25));
            printf("%d ", within(i, k));
            printf("%d ", both(i, k));
            printf("%d ", again(i, k));
            printf("%d ", unless(i, k));
            printf("%d %d\n", g, h);
        }
    for (i = 'a' - 2; i < 'e'; i++)
        for (k = 5; k < 10; k++)
            printf("%d\n", word(i, k));
    printf("%d\n", word(-5, 7));
    left = "to o t ooo zz ttttoo go q and so on, to the end of it all";
    for (i = 0; i < 12; i++)
        printf("%d\n", leaves(i));
    printf("%d\n", unless(4, 5));
    printf("%d\n", summed(v, 5));
    printf("%d %d\n", g, h);
    return 0;
}
