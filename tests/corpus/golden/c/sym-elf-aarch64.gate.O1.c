/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010754. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

/* The number in the lane of a vector that starts so many bits into it. */
static inline uint64_t lane(uint128_t all, int at, int bits)
{
    return (uint64_t)(all >> at) << (64 - bits) >> (64 - bits);
}

static inline int64_t signed_lane(uint128_t all, int at, int bits)
{
    return (int64_t)(lane(all, at, bits) << (64 - bits)) >> (64 - bits);
}

/* Defines the operation on two vectors that makes `made` of each two lanes of `size` bytes. */
#define BY_LANE(name, made) \
static inline uint128_t name(uint128_t a, uint128_t b, int size) \
{ \
    uint128_t all = 0; \
    int bits = 8 * size; \
    for (int at = 0; at < 128; at += bits) { \
        uint64_t u = lane(a, at, bits), v = lane(b, at, bits); \
        int64_t x = signed_lane(a, at, bits), y = signed_lane(b, at, bits); \
        int by = (int8_t)v; \
        (void)u, (void)x, (void)y, (void)by; \
        all |= (uint128_t)lane((uint64_t)(made), 0, bits) << at; \
    } \
    return all; \
}
BY_LANE(NEON_ushl, by < 0 ? (by > -bits ? u >> -by : 0) : by < bits ? u << by : 0)

uint8_t gate(uint32_t param_1, uint32_t param_2)
{
    uint8_t local_1;
    uint8_t local_2;

    if (param_1 * 3 + param_2 != 1000) {
        local_1 = 0;
    } else {
        local_1 = (param_2 ^ param_1) == 328;
    }
    if (!local_1) {
        local_2 = 1;
    } else {
        local_2 = param_1 <= param_2;
    }
    return !local_2;
}

uint32_t low_bits(uint32_t param_1)
{
    uint128_t local_1;
    uint128_t local_2;
    uint128_t local_3;

    local_1 = (uint128_t)param_1 << 96 | ((uint128_t)param_1 << 64 | ((uint64_t)param_1 << 32 | param_1));
    local_2 = NEON_ushl(local_1, ((uint128_t)0xfffffffdfffffffe << 64 | 0xffffffff), 4);
    local_3 = NEON_ushl(local_1, ((uint128_t)0xfffffff9fffffffa << 64 | 0xfffffffbfffffffc), 4);
    return (uint32_t)((uint8_t)local_2 & 0x1) + (uint32_t)((uint8_t)local_3 & 0x1) + ((uint32_t)((uint64_t)((uint64_t)((uint8_t)(local_2 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_2 & 0x1)) >> 32) + (uint32_t)((uint64_t)((uint64_t)((uint8_t)(local_3 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_3 & 0x1)) >> 32)) + ((uint32_t)((uint128_t)((uint128_t)((uint8_t)(local_2 >> 64) & 0x1) << 64 | (uint64_t)((uint64_t)((uint8_t)(local_2 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_2 & 0x1))) >> 64) + (uint32_t)((uint128_t)((uint128_t)((uint8_t)(local_3 >> 64) & 0x1) << 64 | (uint64_t)((uint64_t)((uint8_t)(local_3 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_3 & 0x1))) >> 64) + ((uint32_t)((uint128_t)((uint128_t)((uint8_t)(local_2 >> 96) & 0x1) << 96 | (uint128_t)((uint128_t)((uint8_t)(local_2 >> 64) & 0x1) << 64 | (uint64_t)((uint64_t)((uint8_t)(local_2 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_2 & 0x1)))) >> 96) + (uint32_t)((uint128_t)((uint128_t)((uint8_t)(local_3 >> 96) & 0x1) << 96 | (uint128_t)((uint128_t)((uint8_t)(local_3 >> 64) & 0x1) << 64 | (uint64_t)((uint64_t)((uint8_t)(local_3 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_3 & 0x1)))) >> 96)));
}

uint32_t never(uint32_t param_1)
{
    return (param_1 & 0x1) | 0x2;
}

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint32_t local_6;
    uint32_t local_7;

    if (param_1 < 2) {
        local_1 = 0;
        local_2 = 0;
    } else {
        local_3 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        if (param_1 != 2) {
            local_4 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 16), 0, 10);
            local_1 = (uint32_t)local_3;
            local_2 = (uint32_t)local_4;
        } else {
            local_1 = (uint32_t)local_3;
            local_2 = 0;
        }
    }
    local_5 = gate(local_1, local_2);
    local_6 = low_bits(local_1);
    local_7 = never(local_1);
    printf("%d %d %d\n", (uint64_t)local_5, (uint64_t)local_6, (uint64_t)local_7);
    return 0;
}
