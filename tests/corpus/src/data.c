/* Structures, arrays, strings and calls through pointers. */
#include <stdio.h>
#include <string.h>

struct point {
    int x;
    int y;
    const char *name;
};

static struct point points[4] = {{1, 2, "a"}, {3, 4, "bb"}, {5, 6, "ccc"}, {7, 8, "dddd"}};
static int counter;

int dot(const struct point *p, const struct point *q) { return p->x * q->x + p->y * q->y; }

size_t total_name_length(const struct point *p, int n) {
    size_t total = 0;
    for (int i = 0; i < n; i++)
        total += strlen(p[i].name);
    return total;
}

void reverse(char *s) {
    size_t n = strlen(s);
    for (size_t i = 0; i < n / 2; i++) {
        char t = s[i];
        s[i] = s[n - 1 - i];
        s[n - 1 - i] = t;
    }
}

static int add(int a, int b) { return a + b; }
static int sub(int a, int b) { return a - b; }
static int mul(int a, int b) { return a * b; }

int apply(int which, int a, int b) {
    int (*table[3])(int, int) = {add, sub, mul};
    counter++;
    return table[which % 3](a, b);
}

int max_of(const int *v, int n) {
    int best = v[0];
    for (int i = 1; i < n; i++)
        if (v[i] > best)
            best = v[i];
    return best;
}

int main(int argc, char **argv) {
    char text[32] = "ouroboros";
    int values[6] = {3, 9, 2, 7, 11, 4};
    reverse(text);
    printf("%s %d %zu %d %d %d\n", text, dot(&points[0], &points[argc & 3]),
           total_name_length(points, 4), apply(argc, 6, 7), max_of(values, 6), counter);
    return 0;
}
