/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* Greatest common divisor, by Euclid's remainders. */
uint32_t gcd(uint32_t a, uint32_t b)
{
    uint32_t divisor;
    uint32_t value;
    uint32_t remainder;

    divisor = b;
    value = a;
    while (divisor != 0) {
        remainder = value % divisor;
        value = divisor;
        divisor = remainder;
    }
    return value;
}

/* The n-th Fibonacci number, by plain recursion. */
uint64_t fib(int32_t n)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    if (1 < n) {
        local_1 = fib(n - 1);
        local_2 = fib(n - 2);
        local_3 = local_2 + local_1;
    } else {
        local_3 = (uint64_t)n;
    }
    return local_3;
}

/* Sorts a small code into one of a few classes through a switch. */
uint64_t classify(uint32_t c)
{
    uint64_t local_1;

    switch (c) {
    case 0:
        local_1 = 10;
        break;
    case 1:
        local_1 = 21;
        break;
    case 2:
        local_1 = 32;
        break;
    case 3:
        local_1 = 43;
        break;
    case 4:
        local_1 = 54;
        break;
    case 5:
        local_1 = 65;
        break;
    case 7:
        local_1 = 87;
        break;
    default:
        local_1 = 0xffffffff;
    }
    return local_1;
}

/* The sum of 1 to n. */
uint32_t sum_to(int32_t n)
{
    uint32_t total;
    int32_t i;

    total = 0;
    for (i = 1; i <= n; i++) {
        total += i;
    }
    return total;
}

/* Counts the Collatz steps from n down to 1. */
uint32_t collatz(uint64_t n)
{
    uint64_t value;
    uint32_t steps;

    value = n;
    steps = 0;
    while (value != 1) {
        if ((uint64_t)((uint32_t)value & 0x1) == 0) {
            value >>= 1;
        } else {
            value = value * 3 + 1;
        }
        steps++;
    }
    return steps;
}

int main(int argc, char **argv)
{
    int32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    uint32_t local_8;

    if (argc <= 1) {
        local_1 = 10;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)argv + 8));
        local_1 = local_2;
    }
    local_3 = collatz((uint64_t)(int32_t)(local_1 + 1));
    local_4 = sum_to(local_1);
    local_5 = (uint32_t)(local_1 >> 31) >> 29;
    local_6 = classify(((local_1 + local_5) & 0x7) - local_5);
    local_7 = fib(local_1);
    local_8 = gcd(local_1 * 12, 18);
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", (uint64_t)local_8, local_7, (uint64_t)(uint32_t)local_6, (uint64_t)local_4, (uint64_t)local_3);
    return 0;
}
