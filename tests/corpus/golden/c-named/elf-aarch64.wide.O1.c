/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010ca0, FUN_01010ca4. Left out as code the compiler adds to do
   arithmetic: compiler_rt.udivmod.udivmod__func_187, compiler_rt.udivmod.__udivti3. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

static inline bool carry64(uint64_t a, uint64_t b) { return (uint64_t)(a + b) < a; }
static inline int popcount8(uint8_t a) { return __builtin_popcountll(a); }

/* 64 by 64 bit multiply with a 128-bit result. */
uint128_t mul128(uint64_t a, uint64_t b)
{
    return (uint128_t)b * (uint128_t)a;
}

/* a times b over divisor, with a 128-bit product in between. */
uint64_t muldiv(uint64_t a, uint64_t b, uint64_t divisor)
{
    return (uint128_t)b * (uint128_t)a / (uint128_t)divisor;
}

/* Adds two 128-bit integers passed as halves. */
uint128_t add128(uint64_t a_low, uint64_t a_high, uint64_t b_low, uint64_t b_high)
{
    return ((uint128_t)b_high << 64 | b_low) + ((uint128_t)a_high << 64 | a_low);
}

double average(uint64_t values, uint32_t count)
{
    uint32_t local_1;
    double local_2;
    double local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint64_t local_6;
    double local_7;
    uint64_t local_8;
    uint64_t local_9;
    double local_10;
    uint32_t local_11;
    double local_12;
    uint64_t local_13;
    double local_14;
    uint64_t local_15;
    uint64_t local_16;
    double local_17;
    uint64_t local_18;
    uint64_t local_19;
    double local_20;
    double local_21;

    if ((int32_t)count < 1) {
        if (count != 0) {
            local_1 = 0;
        } else {
            local_1 = 1;
        }
        local_2 = 0.0;
        local_3 = 0.0;
    } else {
        if (4 <= count) {
            local_4 = (uint64_t)count & 0x7ffffffc;
            local_5 = values + 16;
            local_6 = local_4;
            local_7 = 0.0;
            while (1) {
                local_8 = local_6 - 4;
                local_9 = local_5 + 32;
                local_10 = local_7 + *(double *)(local_5 - 16) + *(double *)(local_5 - 8) + *(double *)local_5 + *(double *)(local_5 + 8);
                if (local_6 == 4) break;
                local_5 = local_9;
                local_6 = local_8;
                local_7 = local_10;
            }
            if (local_4 == (uint64_t)count) {
                local_11 = 0;
            } else {
                local_11 = 1;
            }
            local_12 = local_10;
            local_13 = local_4;
            local_14 = local_10;
        } else {
            local_13 = 0;
            local_14 = 0.0;
            local_11 = 1;
        }
        switch (local_11) {
        case 0:
            local_2 = local_12;
            break;
        default:
            local_15 = (uint64_t)count - local_13;
            local_16 = values + (local_13 << 3);
            local_17 = local_14;
            while (1) {
                local_18 = local_16 + 8;
                local_19 = local_15 - 1;
                local_20 = local_17 + *(double *)local_16;
                if (local_15 == 1) break;
                local_15 = local_19;
                local_16 = local_18;
                local_17 = local_20;
            }
            local_2 = local_20;
        }
        local_1 = 0;
    }
    switch (local_1) {
    case 0:
        local_21 = local_2 / (double)(int32_t)count;
        break;
    default:
        local_21 = local_3;
    }
    return local_21;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

/* Rotates a 32-bit value left. */
uint32_t rotl(uint32_t value, uint32_t shift)
{
    uint32_t local_1;

    local_1 = -shift & 0x1f;
    return (value >> local_1) | (value << (32 - local_1));
}

/* Counts set bits by clearing the lowest one each turn. */
uint8_t popcount(uint64_t bits)
{
    return (uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)(popcount8((uint8_t)bits) + popcount8((uint8_t)(bits >> 8))) + popcount8((uint8_t)(bits >> 16))) + popcount8((uint8_t)(bits >> 24))) + popcount8((uint8_t)(bits >> 32))) + popcount8((uint8_t)(bits >> 40))) + popcount8((uint8_t)(bits >> 48))) + popcount8((uint8_t)(bits >> 56));
}

/* FNV-1a hash of a string, 32 bits. */
uint64_t hash(uint64_t text)
{
    uint8_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint32_t local_9;

    local_1 = *(uint8_t *)text;
    if ((uint32_t)local_1 == 0) {
        local_2 = 0x811c9dc5;
    } else {
        local_3 = 0x811c9dc5;
        local_4 = text + 1;
        local_5 = (uint32_t)local_1;
        while (1) {
            local_6 = local_4 + 1;
            local_7 = (local_3 ^ local_5) * 0x1000193;
            local_8 = (uint64_t)local_7;
            local_9 = (uint32_t)*(uint8_t *)local_4;
            if (local_9 == 0) break;
            local_3 = local_7;
            local_4 = local_6;
            local_5 = local_9;
        }
        local_2 = local_8;
    }
    return local_2;
}

int main(int argc, char **argv)
{
    uint64_t local_1;
    uint8_t local_2;
    uint64_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint64_t local_9;
    uint32_t local_10;
    uint64_t local_11;
    uint64_t local_12;
    uint64_t local_13;
    uint64_t local_14;
    uint64_t local_15;
    uint32_t local_16;

    local_1 = *(uint64_t *)argv;
    local_2 = *(uint8_t *)local_1;
    if ((uint32_t)local_2 == 0) {
        local_3 = 0x811c9dc5;
    } else {
        local_4 = 0x811c9dc5;
        local_5 = (uint32_t)local_2;
        local_6 = local_1 + 1;
        while (1) {
            local_7 = local_6 + 1;
            local_8 = (local_4 ^ local_5) * 0x1000193;
            local_9 = (uint64_t)local_8;
            local_10 = (uint32_t)*(uint8_t *)local_6;
            if (local_10 == 0) break;
            local_4 = local_8;
            local_5 = local_10;
            local_6 = local_7;
        }
        local_3 = local_9;
    }
    local_11 = (uint64_t)argc + 0xffff;
    local_12 = (uint64_t)argc * 0x3b9aca07;
    local_13 = local_11 * 0x123456789abcdef;
    local_14 = local_12 + (uint64_t)(((uint128_t)(uint64_t)argc * 0x3b9aca07) >> 64);
    if (!carry64(local_12, (uint64_t)(((uint128_t)(uint64_t)argc * 0x3b9aca07) >> 64))) {
        local_15 = local_14;
    } else {
        local_15 = local_14 + 1;
    }
    local_16 = -argc & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((uint128_t)local_11 * 0x123456789abcdef) >> 64), ((uint64_t)(((uint128_t)local_15 * 0xaaaaaaaaaaaaaaab) >> 64) >> 1) + local_15 * 0x5555555555555555 + (uint64_t)argc * 0x55555555693398ad, 3.0, (double)(0.5f + 1.25f * (float)argc), (uint64_t)((0xdeadbeef >> local_16) | (0xdeadbeef << (32 - local_16))), (uint64_t)(uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)(popcount8((uint8_t)((uint8_t)local_11 * 239)) + popcount8((uint8_t)(local_13 >> 8))) + popcount8((uint8_t)(local_13 >> 16))) + popcount8((uint8_t)(local_13 >> 24))) + popcount8((uint8_t)(local_13 >> 32))) + popcount8((uint8_t)(local_13 >> 40))) + popcount8((uint8_t)(local_13 >> 48))) + popcount8((uint8_t)(local_13 >> 56))), local_3);
    return argc - 1;
}
