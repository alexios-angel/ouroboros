/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. Left out as code the compiler adds to do
   arithmetic: __udivti3. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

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
    return ((uint128_t)param_4 << 64 | param_3) + ((uint128_t)param_2 << 64 | param_1);
}

double average(uint64_t param_1, int32_t param_2)
{
    int32_t local_1;
    double local_2;
    double local_3;

    local_1 = 0;
    local_2 = 0.0;
    while (local_1 < param_2) {
        local_2 = ((double *)param_1)[local_1] + local_2;
        local_1++;
    }
    if (param_2 == 0) {
        local_3 = 0.0;
    } else {
        local_3 = local_2 / (double)param_2;
    }
    return local_3;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

uint32_t rotl(uint32_t param_1, uint32_t param_2)
{
    return (param_1 >> ((uint8_t)-param_2 & 0x1f)) | (param_1 << ((uint8_t)param_2 & 0x1f));
}

uint32_t popcount(uint64_t param_1)
{
    uint64_t local_1;
    uint32_t local_2;

    local_1 = param_1;
    local_2 = 0;
    while (local_1 != 0) {
        local_1 &= (local_1 - 1);
        local_2++;
    }
    return local_2;
}

uint32_t hash(uint64_t param_1)
{
    uint64_t local_1;
    uint32_t local_2;

    local_1 = param_1;
    local_2 = 0x811c9dc5;
    while (*(uint8_t *)local_1 != 0) {
        local_2 = (local_2 ^ ((uint32_t)*(uint8_t *)local_1)) * 0x1000193;
        local_1++;
    }
    return local_2;
}

int main(int param_1, char **param_2)
{
    uint64_t frame_58[5];
    uint128_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    float local_5;
    double local_6;
    uint64_t local_7;
    uint128_t local_8;

    frame_58[0] = 0x3ff8000000000000;
    frame_58[1] = 0x4004000000000000;
    frame_58[2] = 0x400c000000000000;
    frame_58[3] = 0x4012000000000000;
    local_1 = mul128(0x123456789abcdef, (uint64_t)param_1 + 0xffff);
    local_2 = hash(*(uint64_t *)param_2);
    local_3 = popcount((uint64_t)local_1);
    local_4 = rotl(0xdeadbeef, param_1);
    local_5 = scale(1.25f, param_1);
    local_6 = average((uint64_t)frame_58, 4);
    local_7 = muldiv(0x3b9aca07, (uint64_t)param_1, 3);
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(local_1 >> 64), local_7, local_6, (double)local_5, (uint64_t)local_4, (uint64_t)local_3, (uint64_t)local_2);
    local_8 = add128((uint64_t)param_1, (uint64_t)((uint128_t)param_1 >> 64), 0xffffffffffffffff, 0xffffffffffffffff);
    return (uint64_t)local_8;
}
