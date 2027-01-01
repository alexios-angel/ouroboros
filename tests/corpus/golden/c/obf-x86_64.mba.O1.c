/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern int __printf_chk(int flag, const char *format, ...);

uint32_t mba_add(uint32_t param_1, uint32_t param_2)
{
    return param_1 + param_2;
}

uint32_t mba_sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mba_xor(uint32_t param_1, uint32_t param_2)
{
    return param_1 ^ param_2;
}

uint32_t mba_or(uint32_t param_1, uint32_t param_2)
{
    return param_1 | param_2;
}

uint64_t mba_long(uint64_t param_1, uint64_t param_2)
{
    return (param_1 & param_2) * 4;
}

uint32_t mba_three(uint32_t param_1, uint32_t param_2, uint32_t param_3)
{
    return param_1 + param_2 + param_3;
}

uint64_t opaque_even(uint64_t param_1)
{
    return 1;
}

uint64_t opaque_square(void)
{
    return 5;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint32_t local_9;
    uint32_t local_10;
    uint32_t local_11;

    if (1 < param_1) {
        local_1 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        local_2 = (uint32_t)local_1;
    } else {
        local_2 = 7;
    }
    local_3 = param_1 * 3;
    local_4 = opaque_square();
    local_5 = opaque_even((uint64_t)local_2);
    local_6 = mba_three(local_2, local_3, 5);
    local_7 = mba_long((uint64_t)local_2, (uint64_t)local_3);
    local_8 = mba_or(local_2, local_3);
    local_9 = mba_xor(local_2, local_3);
    local_10 = mba_sub(local_2, local_3);
    local_11 = mba_add(local_2, local_3);
    __printf_chk(2, "%u %u %u %u %lu %u %d %d\n", (uint64_t)local_11, (uint64_t)local_10, (uint64_t)local_9, (uint64_t)local_8, local_7, local_6, (uint32_t)local_5, (uint32_t)local_4);
    return 0;
}
