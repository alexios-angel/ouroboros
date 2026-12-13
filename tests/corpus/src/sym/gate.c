/* Small functions whose interesting path needs particular inputs. */
#include <stdio.h>
#include <stdlib.h>

/* Returns 1 for exactly one pair of inputs' worth of arithmetic. */
__attribute__((noinline)) int gate(unsigned x, unsigned y) {
    if (x * 3 + y != 1000)
        return 0;
    if (y >= x)
        return 0;
    if ((x ^ y) != 0x148)
        return 0;
    return 1;
}

/* A loop with a bound: how many of the low eight bits are set. */
__attribute__((noinline)) int low_bits(unsigned value) {
    int count = 0;
    for (int at = 0; at < 8; at++)
        if (value >> at & 1)
            count++;
    return count;
}

/* Two tests that cannot both hold, so the last return is never reached. */
__attribute__((noinline)) int never(unsigned x) {
    if ((x & 1) == 0)
        return 2;
    if ((x * x) % 4 != 1)
        return 99;
    return 3;
}

int main(int argc, char **argv) {
    unsigned a = argc > 1 ? (unsigned)atoi(argv[1]) : 0;
    unsigned b = argc > 2 ? (unsigned)atoi(argv[2]) : 0;
    printf("%d %d %d\n", gate(a, b), low_bits(a), never(a));
    return 0;
}
