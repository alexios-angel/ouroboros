/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, entry, deregister_tm_clones, register_tm_clones, __do_global_dtors_aux,
   frame_dummy, _fini. Left out as code the compiler adds to do arithmetic: __udivti3. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

uint32_t popcount(uint64_t param_1);
uint32_t hash(uint8_t *param_1);

int main(int argc, char **argv)
{
    uint64_t local_1 = (int64_t)argc + 0xffff;
    uint8_t *local_2 = (uint8_t *)*argv;
    uint32_t local_3 = *local_2 == 0 ? 0x811c9dc5 : hash(local_2);
    uint8_t local_4 = (uint8_t)argc & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((uint128_t)local_1 * 0x123456789abcdef) >> 64), (uint64_t)((uint128_t)(uint64_t)argc * 1000000007 / 3), 3.0, (double)((float)argc * 1.25f + 0.5f), (0xdeadbeef << local_4) | (0xdeadbeef >> (32 - local_4)), (uint32_t)popcount(local_1 * 0x123456789abcdef), local_3);
    return argc - 1;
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
    return (((uint128_t)param_4 << 64) | param_3) + (((uint128_t)param_2 << 64) | param_1);
}

double average(double *param_1, int32_t param_2)
{
    bool local_1;
    double local_2;
    double local_3;

    if (param_2 <= 0) {
        local_1 = param_2 == 0;
        local_2 = 0.0;
        local_3 = 0.0;
    } else {
        double *local_4 = param_1 + (int64_t)param_2;
        double local_5;
        bool local_6;
        if ((param_2 & 0x1) == 0) {
            local_5 = 0.0;
            local_6 = false;
        } else {
            local_5 = 0.0 + *param_1;
            param_1++;
            local_6 = param_1 == local_4;
            local_2 = local_5;
        }
        if (!local_6) {
            while (1) {
                double *local_7 = param_1 + 2;
                local_5 = local_5 + *param_1 + param_1[1];
                if (local_7 == local_4) break;
                param_1 = local_7;
            }
            local_2 = local_5;
        }
        local_1 = false;
    }
    return local_1 ? local_3 : local_2 / (double)param_2;
}

float scale(float param_1, int32_t param_2)
{
    return (float)param_2 * param_1 + 0.5f;
}

uint32_t rotl(uint32_t param_1, uint8_t param_2)
{
    uint8_t local_1 = param_2 & 0x1f;
    return (param_1 << local_1) | (param_1 >> (32 - local_1));
}

uint32_t popcount(uint64_t param_1)
{
    uint32_t local_1 = 0;
    while (param_1 != 0) {
        param_1 &= param_1 - 1;
        local_1++;
    }
    return local_1;
}

uint32_t hash(uint8_t *param_1)
{
    uint8_t local_1 = *param_1;
    if (local_1 == 0) return 0x811c9dc5;
    uint32_t local_2 = 0x811c9dc5;
    uint32_t local_3 = local_1;
    uint8_t local_4;
    do {
        local_4 = param_1[1];
        local_2 = (local_2 ^ local_3) * 0x1000193;
        local_3 = local_4;
        param_1++;
    } while (local_4 != 0);
    return local_2;
}
