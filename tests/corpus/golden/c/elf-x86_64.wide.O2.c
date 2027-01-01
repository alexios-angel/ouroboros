/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, entry, deregister_tm_clones, register_tm_clones, __do_global_dtors_aux,
   frame_dummy, _fini. Left out as code the compiler adds to do arithmetic: __udivti3. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

extern int __printf_chk(int flag, const char *format, ...);

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint8_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint64_t local_9;
    uint32_t local_10;
    uint8_t local_11;
    uint32_t local_12;
    uint32_t local_13;
    uint64_t local_14;
    uint32_t local_15;
    uint32_t local_16;
    uint64_t local_17;
    uint64_t local_18;
    uint8_t local_19;

    local_1 = (uint64_t)param_1 + 0xffff;
    local_2 = local_1 * 0x123456789abcdef;
    local_3 = *(uint64_t *)param_2;
    local_4 = *(uint8_t *)local_3;
    if (local_4 == 0) {
        local_5 = 0x811c9dc5;
    } else {
        local_6 = (uint32_t)local_4;
        local_7 = local_3;
        local_8 = 0x811c9dc5;
        while (1) {
            local_9 = local_7 + 1;
            local_10 = (local_6 ^ local_8) * 0x1000193;
            local_11 = *(uint8_t *)(local_7 + 1);
            local_12 = (uint32_t)local_11;
            if (local_11 == 0) break;
            local_6 = local_12;
            local_7 = local_9;
            local_8 = local_10;
        }
        local_5 = local_10;
    }
    if (local_2 == 0) {
        local_13 = 0;
    } else {
        local_14 = local_2;
        local_15 = 0;
        while (1) {
            local_16 = local_15 + 1;
            local_17 = local_14 & (local_14 - 1);
            if (local_17 == 0) break;
            local_14 = local_17;
            local_15 = local_16;
        }
        local_13 = local_16;
    }
    local_18 = (uint64_t)param_1 * 0x3b9aca07;
    local_19 = (uint8_t)param_1 & 0x1f;
    __printf_chk(2, "%llx %llu %f %f %x %d %x\n", (uint64_t)(((uint128_t)local_1 * 0x123456789abcdef) >> 64), (local_18 - ((uint64_t)((((uint128_t)local_18 << 64 | local_18) + ((uint128_t)(uint64_t)(((uint128_t)(uint64_t)param_1 * 0x3b9aca07) >> 64) << 64 | (uint64_t)(((uint128_t)(uint64_t)param_1 * 0x3b9aca07) >> 64))) >> 64) - (((uint64_t)(((uint128_t)(uint64_t)((((uint128_t)local_18 << 64 | local_18) + ((uint128_t)(uint64_t)(((uint128_t)(uint64_t)param_1 * 0x3b9aca07) >> 64) << 64 | (uint64_t)(((uint128_t)(uint64_t)param_1 * 0x3b9aca07) >> 64))) >> 64) * 0xaaaaaaaaaaaaaaab) >> 64) & 0xfffffffffffffffe) + ((uint64_t)(((uint128_t)(uint64_t)((((uint128_t)local_18 << 64 | local_18) + ((uint128_t)(uint64_t)(((uint128_t)(uint64_t)param_1 * 0x3b9aca07) >> 64) << 64 | (uint64_t)(((uint128_t)(uint64_t)param_1 * 0x3b9aca07) >> 64))) >> 64) * 0xaaaaaaaaaaaaaaab) >> 64) >> 1)))) * 0xaaaaaaaaaaaaaaab, 3.0, (double)((float)param_1 * 1.25f + 0.5f), (uint64_t)((0xdeadbeef << local_19) | (0xdeadbeef >> ((uint8_t)(32 - local_19)))), (uint64_t)local_13, local_5);
    return param_1 - 1;
}

uint128_t mul128(uint64_t param_1, uint64_t param_2)
{
    return (uint128_t)param_1 * (uint128_t)param_2;
}

uint64_t muldiv(uint64_t param_1, uint64_t param_2, uint64_t param_3)
{
    return (uint128_t)param_2 * (uint128_t)param_1 / (uint128_t)param_3;
}

uint128_t add128(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    return ((uint128_t)param_4 << 64 | param_3) + ((uint128_t)param_2 << 64 | param_1);
}

double average(uint64_t param_1, int32_t param_2)
{
    uint32_t local_1;
    double local_2;
    double local_3;
    uint64_t local_4;
    uint64_t local_5;
    double local_6;
    uint32_t local_7;
    double local_8;
    uint64_t local_9;
    double local_10;
    uint64_t local_11;
    double local_12;
    uint64_t local_13;
    double local_14;
    double local_15;

    if (param_2 <= 0) {
        if (param_2 != 0) {
            local_1 = 0;
        } else {
            local_1 = 1;
        }
        local_2 = 0.0;
        local_3 = 0.0;
    } else {
        local_4 = param_1 + (uint64_t)param_2 * 8;
        if ((param_2 & 0x1) == 0) {
            local_5 = param_1;
            local_6 = 0.0;
            local_7 = 0;
        } else {
            local_8 = 0.0 + *(double *)param_1;
            local_9 = param_1 + 8;
            if (local_9 == local_4) {
                local_7 = 1;
            } else {
                local_7 = 0;
            }
            local_5 = local_9;
            local_6 = local_8;
            local_10 = local_8;
        }
        switch (local_7) {
        case 0:
            local_11 = local_5;
            local_12 = local_6;
            while (1) {
                local_13 = local_11 + 16;
                local_14 = local_12 + *(double *)local_11 + *(double *)(local_11 + 8);
                if (local_13 == local_4) break;
                local_11 = local_13;
                local_12 = local_14;
            }
            local_2 = local_14;
            break;
        default:
            local_2 = local_10;
        }
        local_1 = 0;
    }
    switch (local_1) {
    case 0:
        local_15 = local_2 / (double)param_2;
        break;
    default:
        local_15 = local_3;
    }
    return local_15;
}

float scale(float param_1, int32_t param_2)
{
    return (float)param_2 * param_1 + 0.5f;
}

uint32_t rotl(uint32_t param_1, uint32_t param_2)
{
    uint8_t local_1;

    local_1 = (uint8_t)param_2 & 0x1f;
    return (param_1 << local_1) | (param_1 >> ((uint8_t)(32 - local_1)));
}

uint32_t popcount(uint64_t param_1)
{
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;

    if (param_1 == 0) {
        local_1 = 0;
    } else {
        local_2 = 0;
        local_3 = param_1;
        do {
            local_4 = local_3 & (local_3 - 1);
            local_2++;
            local_3 = local_4;
        } while (local_4 != 0);
        local_1 = local_2;
    }
    return local_1;
}

uint32_t hash(uint64_t param_1)
{
    uint8_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint64_t local_5;
    uint8_t local_6;

    local_1 = *(uint8_t *)param_1;
    if (local_1 == 0) {
        local_2 = 0x811c9dc5;
    } else {
        local_3 = 0x811c9dc5;
        local_4 = (uint32_t)local_1;
        local_5 = param_1;
        do {
            local_6 = *(uint8_t *)(local_5 + 1);
            local_3 = (local_3 ^ local_4) * 0x1000193;
            local_4 = (uint32_t)local_6;
            local_5++;
        } while (local_6 != 0);
        local_2 = local_3;
    }
    return local_2;
}
