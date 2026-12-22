/* Every way C has to go from one statement to another. */
int printf(const char *format, ...);

int looped(int n) {
    int i, total = 0;
    for (i = 0; i < n; i++) {
        if (i % 3 == 1)
            continue;
        if (i > 20)
            break;
        total += i;
    }
    for (;;)
        if (total-- < 10)
            break;
    while (n--)
        total += n;
    do {
        if (total & 1)
            continue;
        total /= 2;
    } while (--total > 100);
    return total;
}

/* Cases that run on into the next, stand after the default, and are many at once. */
int cased(int c) {
    int found = 0;
    switch (c) {
    case 0:
        return -1;
    case 'a' ... 'f':
        found = 10 - 'a';
        /* fall through */
    case 5:
        found += c;
        break;
    default:
        found = 99;
        break;
    case -2:
    case 7:
        found++;
    }
    switch (found & 1)
    case 1:
        found *= 2;
    return found;
}

/* A break of the switch, and a continue of the loop around it. */
int scanned(const char *text) {
    int depth = 0, words = 0;
    for (; *text; text++) {
        switch (*text) {
        case '(':
            depth++;
            continue;
        case ')':
            if (depth)
                depth--;
            continue;
        case ' ':
            break;
        default:
            words += depth;
        }
        words++;
    }
    return 10 * words + depth;
}

/* A switch whose cases stand inside of a loop. */
void copied(char *to, const char *from, int count) {
    int turns = (count + 3) / 4;
    switch (count % 4) {
    case 0:
        do {
            *to++ = *from++;
        case 3:
            *to++ = *from++;
        case 2:
            *to++ = *from++;
        case 1:
            *to++ = *from++;
        } while (--turns > 0);
    }
}

/* A jump out of two loops, and one back. */
int searched(int wanted) {
    int a, b, tries = 0;
again:
    for (a = 1; a < 10; a++)
        for (b = a; b < 10; b++)
            if (a * b == wanted)
                goto found;
    if (tries++ < 3) {
        wanted++;
        goto again;
    }
    return -1;
found:
    return 100 * tries + 10 * a + b;
}

int called(int n) { return n < 2 ? n : called(n - 1) + called(n - 2); }

/* Nothing comes back from one that ends without a return, and it may end early. */
void reported(int n) {
    if (n & 1) {
        printf("odd ");
        return;
    }
    printf("even ");
}

/* Several inputs of one block, each left another way. */
int left(const int *at, int count) {
    int i, sum = 0;
    for (i = 0; i < count; i++) {
        int one = at[i];
        if (!one)
            return sum;
        while (one > 9) {
            one -= 10;
            if (one == 5)
                goto next;
            if (one == 7)
                break;
        }
        sum += one;
    next:;
    }
    return -sum;
}

int main(int argc, char **argv) {
    static const int numbers[] = {4, 15, 27, 38, 0, 6};
    char room[16] = "";
    int i;
    for (i = -2; i < 9; i++) {
        reported(i);
        printf("%d %d %d ", looped(i * i * argc), cased(i), searched(i * 11));
        printf("%d %d %d\n", cased('a' + i), called(i), left(numbers, i));
    }
    copied(room, "trampolines", 7 + argc);
    printf("%s %d %d\n", room, scanned("a (b (c) d)"), scanned(argc > 1 ? argv[1] : "()"));
    return looped(argc) & 7;
}
