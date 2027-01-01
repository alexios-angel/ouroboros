/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. Left out as code the compiler adds to do
   arithmetic: __udivti3. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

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

double average(uint64_t values, int32_t count)
{
    int32_t local_1;
    double local_2;
    double local_3;

    local_1 = 0;
    local_2 = 0.0;
    while (local_1 < count) {
        local_2 = ((double *)values)[local_1] + local_2;
        local_1++;
    }
    if (count == 0) {
        local_3 = 0.0;
    } else {
        local_3 = local_2 / (double)count;
    }
    return local_3;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

/* Rotates a 32-bit value left. */
uint32_t rotl(uint32_t value, uint32_t shift)
{
    return (value >> ((uint8_t)-shift & 0x1f)) | (value << ((uint8_t)shift & 0x1f));
}

/* Counts set bits by clearing the lowest one each turn. */
uint32_t popcount(uint64_t bits)
{
    uint64_t left;
    uint32_t count;

    left = bits;
    count = 0;
    while (left != 0) {
        left &= (left - 1);
        count++;
    }
    return count;
}

/* FNV-1a hash of a string, 32 bits. */
uint32_t hash(uint64_t text)
{
    uint64_t cursor;
    uint32_t state;

    cursor = text;
    state = 0x811c9dc5;
    while (*(uint8_t *)cursor != 0) {
        state = (state ^ ((uint32_t)*(uint8_t *)cursor)) * 0x1000193;
        cursor++;
    }
    return state;
}

int main(int argc, char **argv)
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
    local_1 = mul128(0x123456789abcdef, (uint64_t)argc + 0xffff);
    local_2 = hash(*(uint64_t *)argv);
    local_3 = popcount((uint64_t)local_1);
    local_4 = rotl(0xdeadbeef, argc);
    local_5 = scale(1.25f, argc);
    local_6 = average((uint64_t)frame_58, 4);
    local_7 = muldiv(0x3b9aca07, (uint64_t)argc, 3);
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(local_1 >> 64), local_7, local_6, (double)local_5, (uint64_t)local_4, (uint64_t)local_3, (uint64_t)local_2);
    local_8 = add128((uint64_t)argc, (uint64_t)((uint128_t)argc >> 64), 0xffffffffffffffff, 0xffffffffffffffff);
    return (uint64_t)local_8;
}
