/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010894. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint8_t DAT_0100046c[32] = {
    10, 0, 0, 0, 21, 0, 0, 0, 32, 0, 0, 0, 43, 0, 0, 0, 54, 0, 0, 0, 65, 0, 0, 0, 255, 255, 255,
    255, 87
};

uint64_t gcd(uint64_t param_1, uint32_t param_2)
{
    if (param_2 == 0) return param_1;
    uint32_t local_1 = param_1;
    uint64_t local_3;
    while (1) {
        uint32_t local_2 = param_2 == 0 ? 0 : local_1 / param_2;
        local_3 = param_2;
        uint32_t local_4 = local_2 * param_2;
        uint32_t local_5 = local_1 - local_4;
        if (local_1 == local_4) break;
        local_1 = param_2;
        param_2 = local_5;
    }
    return local_3;
}

uint64_t fib(int32_t param_1)
{
    uint64_t local_2;

    if (param_1 >= 2) {
        uint32_t local_1 = param_1;
        local_2 = 0;
        bool local_4;
        do {
            uint64_t local_3 = fib(local_1 - 1);
            local_4 = local_1 >= 4;
            local_1 -= 2;
            local_2 += local_3;
        } while (local_4);
        param_1 = local_1;
    } else {
        local_2 = 0;
    }
    return local_2 + (int64_t)param_1;
}

uint32_t classify(uint32_t param_1)
{
    static const uint32_t DAT_0100046c[8] = {10, 21, 32, 43, 54, 65, 0xffffffff, 87};

    if (param_1 > 7) return 0xffffffff;
    return DAT_0100046c[param_1];
}

uint32_t sum_to(int32_t param_1)
{
    if (param_1 < 1) return 0;
    return (param_1 << 1) + (uint32_t)(((uint64_t)(uint32_t)(param_1 - 1) * (uint64_t)(uint32_t)(param_1 - 2)) >> 1) - 1;
}

uint32_t collatz(uint64_t param_1)
{
    uint32_t local_1 = 0;
    while (param_1 != 1) {
        local_1++;
        param_1 = (param_1 & 0x1) == 0 ? param_1 >> 1 : param_1 * 3 + 1;
    }
    return local_1;
}

int main(int argc, char **argv)
{
    int32_t local_1;

    if (argc < 2) {
        local_1 = 10;
    } else {
        local_1 = atoi(argv[1]);
    }
    uint64_t local_2 = fib(local_1);
    int32_t local_3 = 0 - local_1;
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", (uint32_t)gcd(local_1 * 12, 18), local_2, classify(local_3 < 0 ? local_1 & 0x7 : -(local_3 & 0x7)), sum_to(local_1), collatz(local_1 + 1));
    return 0;
}
