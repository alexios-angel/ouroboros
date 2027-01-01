/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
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

uint32_t flat_gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint8_t local_4;
    uint32_t local_5;

    local_1 = param_2;
    local_2 = param_1;
    do {
        local_4 = local_1 == 0;
        if (!local_4) {
            local_5 = local_2 % local_1;
        }
        local_3 = local_2;
        local_2 = local_1;
        local_1 = local_5;
    } while (!local_4);
    return local_3;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint32_t flat_steps(uint32_t param_1)
{
    return (param_1 + 1) * 3 - 7;
}

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint32_t local_7;

    if (param_1 <= 1) {
        local_1 = 48;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)param_2 + 8));
        local_1 = local_2;
    }
    local_3 = param_1 * 36;
    local_4 = flat_steps(local_1);
    local_5 = plain_steps(local_1);
    local_6 = flat_gcd(local_1, local_3);
    local_7 = plain_gcd(local_1, local_3);
    printf("%u %u %d %d\n", (uint64_t)local_7, (uint64_t)local_6, (uint64_t)local_5, (uint64_t)local_4);
    return 0;
}
