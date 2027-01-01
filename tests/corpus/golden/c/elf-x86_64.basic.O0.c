/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint32_t gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;

    local_1 = param_2;
    local_2 = param_1;
    while (local_1 != 0) {
        local_3 = local_2 % local_1;
        local_2 = local_1;
        local_1 = local_3;
    }
    return local_2;
}

uint64_t fib(int32_t param_1)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    if (1 < param_1) {
        local_1 = fib(param_1 - 1);
        local_2 = fib(param_1 - 2);
        local_3 = local_2 + local_1;
    } else {
        local_3 = (uint64_t)param_1;
    }
    return local_3;
}

uint64_t classify(uint32_t param_1)
{
    uint64_t local_1;

    switch (param_1) {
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

uint32_t sum_to(int32_t param_1)
{
    uint32_t local_1;
    int32_t local_2;

    local_1 = 0;
    for (local_2 = 1; local_2 <= param_1; local_2++) {
        local_1 += local_2;
    }
    return local_1;
}

uint32_t collatz(uint64_t param_1)
{
    uint64_t local_1;
    uint32_t local_2;

    local_1 = param_1;
    local_2 = 0;
    while (local_1 != 1) {
        if ((uint64_t)((uint32_t)local_1 & 0x1) == 0) {
            local_1 >>= 1;
        } else {
            local_1 = local_1 * 3 + 1;
        }
        local_2++;
    }
    return local_2;
}

int main(int param_1, char **param_2)
{
    int32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    uint32_t local_8;

    if (param_1 <= 1) {
        local_1 = 10;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)param_2 + 8));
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
