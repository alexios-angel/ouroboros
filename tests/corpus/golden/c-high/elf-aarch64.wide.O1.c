/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010ca0, FUN_01010ca4. Left out as code the compiler adds to do
   arithmetic: compiler_rt.udivmod.udivmod__func_187, compiler_rt.udivmod.__udivti3. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

static inline bool carry64(uint64_t a, uint64_t b) { return (uint64_t)(a + b) < a; }
static inline int popcount8(uint8_t a) { return __builtin_popcountll(a); }

uint128_t mul128(uint64_t param_1, uint64_t param_2)
{
    return (uint128_t)param_2 * (uint128_t)param_1;
}

uint64_t muldiv(uint64_t param_1, uint64_t param_2, uint64_t param_3)
{
    return (uint128_t)param_2 * (uint128_t)param_1 / (uint128_t)param_3;
}

uint128_t add128(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    return (((uint128_t)param_4 << 64) | param_3) + (((uint128_t)param_2 << 64) | param_1);
}

double average(double *param_1, uint32_t param_2)
{
    bool local_1;
    double local_2;
    double local_3;

    if ((int32_t)param_2 < 1) {
        local_1 = param_2 == 0;
        local_2 = 0.0;
        local_3 = 0.0;
    } else {
        uint64_t local_4;
        double local_7;
        bool local_10;
        if (param_2 >= 4) {
            local_4 = (uint64_t)param_2 & 0x7ffffffc;
            double *local_5 = param_1 + 2;
            uint64_t local_6 = local_4;
            local_7 = 0.0;
            while (1) {
                uint64_t local_8 = local_6 - 4;
                double *local_9 = local_5 + 4;
                local_7 = local_7 + local_5[-2] + local_5[-1] + *local_5 + local_5[1];
                if (local_6 == 4) break;
                local_5 = local_9;
                local_6 = local_8;
            }
            local_10 = local_4 != param_2;
            local_2 = local_7;
        } else {
            local_4 = 0;
            local_2 = 0.0;
            local_10 = true;
        }
        if (local_10) {
            uint64_t local_11 = param_2 - local_4;
            double *local_12 = param_1 + local_4;
            while (1) {
                double *local_13 = local_12 + 1;
                uint64_t local_14 = local_11 - 1;
                local_2 += *local_12;
                if (local_11 == 1) break;
                local_11 = local_14;
                local_12 = local_13;
            }
        } else {
            local_2 = local_7;
        }
        local_1 = false;
    }
    return local_1 ? local_3 : local_2 / (double)(int32_t)param_2;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

uint32_t rotl(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1 = -param_2 & 0x1f;
    return (param_1 >> local_1) | (param_1 << (32 - local_1));
}

uint8_t popcount(uint64_t param_1)
{
    return popcount8((uint8_t)param_1) + popcount8((uint8_t)(param_1 >> 8)) + popcount8((uint8_t)(param_1 >> 16)) + popcount8((uint8_t)(param_1 >> 24)) + popcount8((uint8_t)(param_1 >> 32)) + popcount8((uint8_t)(param_1 >> 40)) + popcount8((uint8_t)(param_1 >> 48)) + popcount8((uint8_t)(param_1 >> 56));
}

uint64_t hash(uint8_t *param_1)
{
    uint8_t local_1 = *param_1;
    if ((uint32_t)local_1 == 0) return 0x811c9dc5;
    uint32_t local_2 = 0x811c9dc5;
    uint8_t *local_3 = param_1 + 1;
    uint32_t local_4 = local_1;
    uint64_t local_6;
    while (1) {
        uint8_t *local_5 = local_3 + 1;
        local_2 = (local_2 ^ local_4) * 0x1000193;
        local_6 = local_2;
        local_4 = *local_3;
        if (local_4 == 0) break;
        local_3 = local_5;
    }
    return local_6;
}

int main(int argc, char **argv)
{
    uint8_t *local_1 = (uint8_t *)*argv;
    uint64_t local_2 = (uint32_t)*local_1 == 0 ? 0x811c9dc5 : hash(local_1);
    uint64_t local_3 = (int64_t)argc + 0xffff;
    uint64_t local_4 = (int64_t)argc * 1000000007;
    uint64_t local_5 = local_3 * 0x123456789abcdef;
    uint64_t local_6 = local_4 + (uint64_t)(((uint128_t)(uint64_t)argc * 1000000007) >> 64);
    uint64_t local_7 = !carry64(local_4, (uint64_t)(((uint128_t)(uint64_t)argc * 1000000007) >> 64)) ? local_6 : local_6 + 1;
    uint32_t local_8 = -argc & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((uint128_t)local_3 * 0x123456789abcdef) >> 64), local_7 / 3 + local_7 * 0x5555555555555555 + (int64_t)argc * 0x55555555693398ad, 3.0, (double)(0.5f + 1.25f * (float)argc), (0xdeadbeef >> local_8) | (0xdeadbeef << (32 - local_8)), (uint8_t)(popcount8(((uint8_t)argc - 1) * 239) + popcount8((uint8_t)(local_5 >> 8)) + popcount8((uint8_t)(local_5 >> 16)) + popcount8((uint8_t)(local_5 >> 24)) + popcount8((uint8_t)(local_5 >> 32)) + popcount8((uint8_t)(local_5 >> 40)) + popcount8((uint8_t)(local_5 >> 48)) + popcount8((uint8_t)(local_5 >> 56))), (uint32_t)local_2);
    return argc - 1;
}
