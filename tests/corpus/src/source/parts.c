/* Work that stands deep in loops and branches, and would read better as a function. */
int printf(const char *format, ...);
void exit(int status);

/* The deep part is told two things, and gives one back. */
int primes(int rows, int columns) {
    int total = 0;
    for (int row = 0; row < rows; row++) {
        for (int column = 0; column < columns; column++) {
            int n = row * columns + column;
            int found = n > 1;
            for (int d = 2; d * d <= n; d++) {
                if (n % d == 0) {
                    found = 0;
                    break;
                }
            }
            if (found)
                total += n;
        }
    }
    return total;
}

/* It works on an array, and on a number that is set on some ways only. */
int spelled(const char *text) {
    int counts[26], most = 0;
    for (int i = 0; i < 26; i++)
        counts[i] = 0;
    while (*text) {
        if (*text != ' ') {
            for (const char *p = text; *p && *p != ' '; p++) {
                if (*p >= 'a' && *p <= 'z') {
                    counts[*p - 'a']++;
                    if (counts[*p - 'a'] > most)
                        most = counts[*p - 'a'];
                }
            }
        }
        while (*text && *text != ' ')
            text++;
        while (*text == ' ')
            text++;
    }
    return most;
}

struct range {
    int low, high, seen;
};

void note(struct range *range, int value) {
    range->seen += value & 1;
}

/* It works on a structure. */
int widest(const int *grid, int width, int height) {
    int most = 0;
    for (int y = 0; y < height; y++) {
        struct range row = {99, -99, 0};
        for (int x = 0; x < width; x++) {
            int value = grid[y * width + x];
            if (value % 3) {
                if (value < row.low)
                    row.low = value;
                if (value > row.high)
                    row.high = value;
                note(&row, value);
            }
        }
        if (row.seen && row.high - row.low > most)
            most = row.high - row.low;
    }
    return most;
}

/* It calls the function it was taken out of. */
int worked(const char *steps, int value) {
    for (; *steps; steps++) {
        switch (*steps) {
        case '+':
            value++;
            break;
        case '*':
            value *= 2;
            break;
        case '(':
            for (int turn = 0; turn < 3; turn++) {
                if (value < 1000) {
                    if (value % 3)
                        value = worked(steps + 1, value);
                    else
                        value += 2;
                }
            }
            while (steps[1] && *steps != ')')
                steps++;
            break;
        case ')':
            return value;
        }
    }
    return value;
}

/* It has a deep part of its own. */
int squares(int most) {
    int found = 0;
    for (int a = 1; a < most; a++) {
        for (int b = a; b < most; b++) {
            for (int c = b; c < most; c++) {
                if (a * a + b * b == c * c) {
                    for (int d = a; d > 1; d--) {
                        if (a % d == 0 && b % d == 0 && c % d == 0)
                            found += 100;
                    }
                    found++;
                }
            }
        }
    }
    return found;
}

/* It leaves the loop or the function it stands in, and has to stay. */
int first(const int *grid, int width, int height, int wanted) {
    for (int y = 0; y < height; y++) {
        for (int x = 0; x < width; x++) {
            if (grid[y * width + x] == wanted) {
                if (x & 1)
                    return y * width + x;
                if (y & 1)
                    break;
            }
        }
    }
    return -1;
}

/* Two numbers go on from it, and it has to stay. */
int both(const int *grid, int width, int height) {
    int even = 0, odd = 1;
    for (int y = 0; y < height; y++) {
        for (int x = 0; x < width; x++) {
            int value = grid[y * width + x];
            if (value & 1) {
                if (value > odd)
                    odd = value + even;
            } else if (value > even) {
                even = value + odd;
            }
        }
    }
    return even * 1000 + odd;
}

/* It may end the program. */
void checked(const int *numbers, int n, int least) {
    for (int i = 0; i < n; i++) {
        if (numbers[i] >= least) {
            for (int j = i + 1; j < n; j++) {
                if (numbers[i] == numbers[j]) {
                    printf("%d twice\n", numbers[i]);
                    if (j > 8)
                        exit(3);
                }
            }
        }
        printf("%d\n", numbers[i]);
    }
}

int main(void) {
    int grid[12];
    for (int i = 0; i < 12; i++)
        grid[i] = i * 7 % 5 + i % 4;
    printf("%d %d\n", primes(5, 7), spelled("the quick brown fox jumps over the lazy dog"));
    printf("%d %d\n", widest(grid, 4, 3), both(grid, 4, 3));
    printf("%d %d\n", first(grid, 4, 3, 5), first(grid, 4, 3, 9));
    printf("%d %d %d\n", worked("+*(*+(+)+)*+", 3), worked("+(*(++)", 1), squares(21));
    checked(grid, 12, 4);
    return 0;
}
