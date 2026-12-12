/* Mixed boolean-arithmetic: each function hides a plain operation. Harmless. */
#include <stdio.h>
#include <stdlib.h>

/* x + y */
__attribute__((noinline)) unsigned mba_add(unsigned x, unsigned y) {
    return (x ^ y) + 2 * (x & y);
}

/* x - y */
__attribute__((noinline)) unsigned mba_sub(unsigned x, unsigned y) {
    return (x ^ y) - 2 * (~x & y);
}

/* x ^ y */
__attribute__((noinline)) unsigned mba_xor(unsigned x, unsigned y) {
    return (x | y) - (x & y);
}

/* x | y */
__attribute__((noinline)) unsigned mba_or(unsigned x, unsigned y) {
    return (x + y) - (x & y) + 0 * (x ^ y);
}

/* 4 * (x & y), the long way round */
__attribute__((noinline)) unsigned long mba_long(unsigned long x, unsigned long y) {
    return 3 * (x | y) - 2 * (x ^ y) - (~x & y) - (x & ~y) + 2 * (x & y) - (x & y);
}

/* x + y + z */
__attribute__((noinline)) unsigned mba_three(unsigned x, unsigned y, unsigned z) {
    unsigned s = (x ^ y) + 2 * (x & y);
    return (s | z) + (s & z);
}

/* always 1: a product of neighbours is even */
__attribute__((noinline)) int opaque_even(int x) {
    if ((x * (x + 1)) % 2 == 0)
        return 1;
    return x * 7 + 3;
}

/* always 5: a square is never 2 or 3 modulo 4 */
__attribute__((noinline)) int opaque_square(unsigned x) {
    if ((x * x) & 2)
        return (int)x - 9;
    return 5;
}

int main(int argc, char **argv) {
    unsigned a = argc > 1 ? (unsigned)atoi(argv[1]) : 7, b = (unsigned)argc * 3;
    printf("%u %u %u %u %lu %u %d %d\n", mba_add(a, b), mba_sub(a, b), mba_xor(a, b),
           mba_or(a, b), mba_long(a, b), mba_three(a, b, 5), opaque_even((int)a),
           opaque_square(b));
    return 0;
}
