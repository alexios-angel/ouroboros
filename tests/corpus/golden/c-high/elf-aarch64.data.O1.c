/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_010109c0, FUN_010109c4. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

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
BY_LANE(NEON_smax, x > y ? x : y)

/* Defines the operation on one vector, `wide` bytes long, that makes `made` of two lanes of
   `size` bytes until one number is left. */
#define ACROSS_LANES(name, made) \
static inline uint64_t name(uint128_t a, int size, int wide) \
{ \
    int bits = 8 * size; \
    uint64_t u = lane(a, 0, bits); \
    for (int at = bits; at < 8 * wide; at += bits) { \
        uint64_t v = lane(a, at, bits); \
        int64_t x = signed_lane(u, 0, bits), y = signed_lane(v, 0, bits); \
        (void)x, (void)y; \
        u = lane((uint64_t)(made), 0, bits); \
    } \
    return u; \
}
ACROSS_LANES(neon_smaxv, x > y ? x : y)
#define NEON_smaxv(a, size) neon_smaxv(a, size, sizeof(a))

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

uint32_t add(uint32_t param_1, uint32_t param_2);
uint32_t sub(uint32_t param_1, uint32_t param_2);
uint32_t mul(uint32_t param_1, uint32_t param_2);

uint64_t DAT_01020a20[3] = {(uint64_t)add, (uint64_t)sub, (uint64_t)mul};
uint64_t points[8] = {
    0x200000001, (uint64_t)"a", 0x400000003, (uint64_t)"bb", 0x600000005, (uint64_t)"ccc",
    0x800000007, (uint64_t)"dddd"
};
uint32_t counter;

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_2->field_0 * param_1->field_0 + param_2->field_4 * param_1->field_4;
}

uint64_t total_name_length(uint64_t *param_1, int32_t param_2)
{
    if (param_2 < 1) return 0;
    uint64_t local_1 = 0;
    uint64_t local_2 = (uint32_t)param_2;
    uint64_t *local_3 = param_1 + 1;
    bool local_5;
    do {
        uint64_t local_4 = strlen((const char *)*local_3);
        local_5 = local_2 != 1;
        local_1 += local_4;
        local_2--;
        local_3 += 2;
    } while (local_5);
    return local_1;
}

uint64_t reverse(uint8_t *param_1)
{
    uint64_t local_1 = strlen(param_1);
    uint64_t local_2 = local_1 >> 1;
    if (local_2 != 0) {
        uint8_t *local_3 = param_1 + local_1 - 1;
        bool local_5;
        do {
            uint8_t local_4 = *param_1;
            *param_1 = *local_3;
            *local_3 = local_4;
            local_5 = local_2 != 1;
            local_2--;
            local_3--;
            param_1++;
        } while (local_5);
    }
    return local_1;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint64_t param_3)
{
    uint64_t local_1 = DAT_01020a20[param_1 % 3];
    counter++;
    return ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))local_1)((uint64_t)param_2, (uint64_t)(uint32_t)param_3, param_3, local_1);
}

uint32_t add(uint32_t param_1, uint32_t param_2)
{
    return param_2 + param_1;
}

uint32_t sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mul(uint32_t param_1, uint32_t param_2)
{
    return param_2 * param_1;
}

uint32_t max_of(uint64_t param_1, uint32_t param_2)
{
    uint32_t local_1 = *(uint32_t *)param_1;
    if ((int32_t)param_2 < 2) return local_1;
    uint32_t local_11;
    bool local_12;
    uint64_t local_13;
    if (param_2 >= 9) {
        uint128_t local_2 = ((uint128_t)local_1 << 96) | (((uint128_t)local_1 << 64) | (((uint64_t)local_1 << 32) | local_1));
        uint64_t local_3 = (uint64_t)param_2 - 1;
        uint64_t local_4 = local_3 & 0xfffffffffffffff8;
        uint64_t local_5 = param_1 + 20;
        uint64_t local_6 = local_4;
        uint128_t local_7 = local_2;
        while (1) {
            uint128_t local_8 = *(uint128_t *)local_5;
            uint64_t local_9 = local_6 - 8;
            uint64_t local_10 = local_5 + 32;
            local_2 = NEON_smax(*(uint128_t *)(local_5 - 16), local_2, 4);
            local_7 = NEON_smax(local_8, local_7, 4);
            if (local_6 == 8) break;
            local_5 = local_10;
            local_6 = local_9;
        }
        local_11 = NEON_smaxv(NEON_smax(local_2, local_7, 4), 4);
        local_12 = local_3 != local_4;
        local_1 = local_11;
        local_13 = local_4 | 0x1;
    } else {
        local_13 = 1;
        local_12 = true;
    }
    if (!local_12) return local_11;
    int32_t local_14 = local_1;
    uint64_t local_15 = param_2 - local_13;
    uint64_t local_16 = param_1 + (local_13 << 2);
    uint32_t local_19;
    while (1) {
        uint64_t local_17 = local_16 + 4;
        int32_t local_18 = *(uint32_t *)local_16;
        local_19 = local_14 < local_18 ? local_18 : local_14;
        uint64_t local_20 = local_15 - 1;
        if (local_15 == 1) break;
        local_14 = local_19;
        local_15 = local_20;
        local_16 = local_17;
    }
    return local_19;
}

int main(int argc)
{
    uint64_t frame_50[4];

    frame_50[0] = 0x6f726f626f72756f;
    frame_50[1] = 115;
    frame_50[2] = 0;
    frame_50[3] = 0;
    reverse((uint8_t *)frame_50);
    uint64_t local_1 = (uint64_t)(argc & 0x3) << 4;
    uint32_t local_2 = *(uint32_t *)(local_1 + (uint64_t)points);
    uint32_t local_3 = *(uint32_t *)(local_1 + ((uint64_t)points + 4));
    uint32_t local_4 = apply(argc, 6, 7);
    printf("%s %d %zu %d %d %d\n", frame_50, local_2 + (local_3 << 1), (uint64_t)10, local_4, 11, counter);
    return 0;
}
