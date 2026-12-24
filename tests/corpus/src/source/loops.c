/* Loops that work out what they are left by, and go on with it. */
int printf(const char *format, ...);

int hashed(const char *text) {
    int hash = 7;
    for (;;) {
        int letter = *text;
        if (!letter)
            break;
        hash = (hash * 31) ^ (letter * letter);
        text++;
    }
    return hash;
}

/* What is worked out is read once the loop is left. */
int first(const char *text) {
    int letter;
    for (;;) {
        letter = *text;
        if (letter != ' ')
            break;
        text++;
    }
    return letter * 2 + letter % 7;
}

/* Another loop comes right after the test. */
int halved(int n) {
    int i = 1, steps = 0;
    for (;;) {
        int next = i + 1;
        if (next >= n)
            break;
        for (int left = next; left % 2 == 0; left /= 2)
            steps += left;
        i = next;
    }
    return steps * 100 + i;
}

/* One test after another. */
int before(const int *numbers, int n, int wanted) {
    int i = 0, sum = 0;
    while (i < n) {
        int number = numbers[i];
        if (number == wanted)
            break;
        sum += number * number;
        i++;
    }
    return sum;
}

/* Left by its own test, or once there is enough. */
int enough(int i, int most) {
    int sum = 0;
    for (;;) {
        int square = i * i;
        if (square > most)
            break;
        sum += square;
        if (sum > 2 * most)
            break;
        i++;
    }
    return sum * 100 + i;
}

const char *input;
int letter, left, most;

int next(void) {
    return *input ? *input++ : -1;
}

/* Each turn begins by setting what its test asks about. */
int spaces(const char *text) {
    int found = 0;
    input = text;
    while ((letter = next()) != -1 && letter != '.')
        if (letter == ' ')
            found++;
    return found * 1000 + letter;
}

int down(int from) {
    int sum = 0;
    left = from;
    while (--left)
        sum += left * left;
    return sum;
}

int up(int to) {
    int sum = 0;
    left = 0;
    most = to;
    while (left++ < most)
        sum += left * 3;
    return sum * 10 + left;
}

/* The bound is worked out on every turn, and is the same on each. */
int pairs(int n) {
    int i = 0, sum = 0, half;
    for (;;) {
        half = (n * n + 7 * n) / 3 - n % 5 * 2 + (n ^ 21);
        if (i >= half)
            break;
        sum += half / (i + 1);
        i++;
    }
    return sum * 10 + half;
}

int main(void) {
    static const int numbers[] = {3, 1, 4, 1, 5, 9, 2, 6};
    printf("%d %d\n", hashed("loops"), hashed(""));
    printf("%d %d\n", first("  two"), first(""));
    printf("%d %d %d\n", halved(12), halved(3), halved(0));
    printf("%d %d %d\n", before(numbers, 8, 9), before(numbers, 8, 7), before(numbers, 0, 3));
    printf("%d %d %d\n", enough(1, 100), enough(9, 100), enough(11, 100));
    printf("%d %d\n", spaces("one more word. two"), spaces("no end"));
    printf("%d %d %d\n", down(5), up(4), up(-2));
    printf("%d %d\n", pairs(4), pairs(9));
    return 0;
}
