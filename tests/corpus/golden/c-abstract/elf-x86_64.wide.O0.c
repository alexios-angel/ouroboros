/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. Left out as code the compiler adds to do
   arithmetic: __udivti3. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));
typedef __int128 int128_t __attribute__((aligned(1)));

static inline int popcount64(uint64_t a) { return __builtin_popcountll(a); }
static inline uint32_t rotl32(uint32_t a, int by) { return a << (by & 31) | a >> (-by & 31); }

static inline uint32_t fnv1a32(const void *text)
{
    uint32_t hash = 0x811c9dc5;
    for (const uint8_t *at = (const uint8_t *)text; *at; at++) hash = (hash ^ *at) * 0x1000193;
    return hash;
}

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

double average(double *param_1, int32_t param_2)
{
    double local_2 = 0.0;
    for (int32_t local_1 = 0; local_1 < param_2; local_1++) {
        local_2 += param_1[local_1];
    }
    return param_2 == 0 ? 0.0 : local_2 / (double)param_2;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

uint32_t rotl(uint32_t param_1, uint32_t param_2)
{
    return rotl32(param_1, param_2);
}

uint32_t popcount(uint64_t param_1)
{
    return popcount64(param_1);
}

uint32_t hash(uint8_t *param_1)
{
    return fnv1a32(param_1);
}

int main(int argc, char **argv)
{
    uint64_t frame_58[5] = {0x3ff8000000000000, 0x4004000000000000, 0x400c000000000000, 0x4012000000000000};

    uint128_t local_1 = mul128(0x123456789abcdef, (int64_t)argc + 0xffff);
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(local_1 >> 64), muldiv(1000000007, (int64_t)argc, 3), average((double *)frame_58, 4), (double)scale(1.25f, argc), rotl(0xdeadbeef, argc), popcount((uint64_t)local_1), hash(*argv));
    return add128((int64_t)argc, (uint64_t)((int128_t)argc >> 64), 0xffffffffffffffff, 0xffffffffffffffff);
}
