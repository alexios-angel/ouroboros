/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));
typedef __int128 int128_t __attribute__((aligned(1)));

int32_t widened(int8_t param_1, uint8_t param_2, uint16_t param_3)
{
    return (int32_t)param_1 * (uint32_t)param_2 - (uint32_t)param_3;
}

int32_t compared(uint32_t param_1, uint32_t param_2, int64_t param_3)
{
    return (uint32_t)(param_1 < param_2) + (uint32_t)((int32_t)param_1 < param_3) * 2 + (uint32_t)(param_3 <= param_2) * 4 + (uint32_t)(param_1 == param_2) * 8 + (uint32_t)((int32_t)param_1 <= 7) * 16 + (uint32_t)(param_3 != (int32_t)param_1) * 32;
}

int32_t cut(uint16_t param_1)
{
    return (uint32_t)(uint8_t)((uint8_t)param_1 - 56) + (int32_t)(int16_t)(param_1 - 1) * 3 + 5 + (uint32_t)(uint8_t)param_1 * 7;
}

int32_t stepped(uint8_t param_1, uint32_t param_2)
{
    return (uint32_t)param_1 + (uint32_t)(uint8_t)(param_1 + 2) * 14 + param_2 * 25 - 40;
}

int64_t shifted(int32_t param_1, uint32_t param_2, uint32_t param_3)
{
    int32_t local_1 = param_1 >> ((int32_t)param_3);
    uint32_t local_2 = param_2 << param_3;
    return (int64_t)(local_1 >> 3) + (uint64_t)(local_2 >> 1) * 3 + (uint64_t)((int64_t)((int64_t)param_1 * 0x200000000) >> ((int32_t)param_3)) - (int64_t)(int32_t)(~local_1 & 0xff) + (uint64_t)(-local_2 >> 28) + 0x80000000;
}

int32_t divided(uint32_t param_1, int32_t param_2, uint32_t param_3)
{
    return (uint32_t)((int32_t)param_1 / param_2) * 100 + (uint32_t)((int32_t)param_1 % param_2) - param_1 / param_3 % 1000;
}

uint8_t assigned(uint8_t param_1, uint8_t param_2)
{
    return (int32_t)(uint8_t)((int32_t)(uint8_t)((int32_t)(uint8_t)((uint32_t)(((((param_1 + param_2) * 3 - 7) ^ param_2) | 0x11) & 0xfd) << 1) / 3) % 50) >> 1;
}

double real(float param_1, int32_t param_2, uint64_t param_3)
{
    float local_1 = param_1 * 1.5f;
    double local_2 = (double)(param_1 / (float)3 + (float)param_2) - (double)(int32_t)(int32_t)local_1 + (double)(uint128_t)param_3;
    double local_3 = (double)local_1;
    return (int32_t)((double)param_2 * 2.5) != 0 ? (local_3 < local_2 && !(local_1 != local_1) ? local_2 : -local_2) / (double)2 : local_3;
}

int32_t back(double param_1, float param_2)
{
    return (uint32_t)(int64_t)param_1 + (uint32_t)(uint8_t)(int32_t)param_1 + (uint32_t)(int64_t)-param_2 + (uint32_t)(param_1 != 0.0 && param_2 != 0.0f);
}

int32_t chosen(int32_t param_1, int32_t param_2)
{
    bool local_1 = param_1 != 0;
    uint32_t local_2 = local_1 ? param_1 : param_2;
    bool local_3 = param_1 > 2;
    uint32_t local_4 = local_3 ? local_3 ? param_2 : 0 : 9;
    bool local_5;
    bool local_6;
    if (local_1) {
        if (param_2 != 0) {
            local_5 = true;
            local_6 = true;
        } else {
            local_6 = false;
        }
    } else {
        local_6 = false;
    }
    uint32_t local_7 = local_2 + (local_6 ? local_5 : local_2 == 0);
    return param_2 < param_1 ? local_7 + local_4 : (uint32_t)((int32_t)(param_2 + 1) % 5) - local_7;
}

uint64_t top(uint64_t param_1, int64_t param_2)
{
    return (uint64_t)(((uint128_t)param_1 * (uint128_t)param_1) >> 64) + (uint64_t)((int128_t)((int128_t)param_2 * (int128_t)param_2) >> 60);
}

int32_t sized(int32_t param_1)
{
    if (param_1 < 0) return 0xffffffff;
    return param_1 < 40 ? 0 : 40;
}

int32_t letter(int8_t param_1)
{
    uint32_t local_1;
    bool local_2;

    if ((int32_t)param_1 >= 97) {
        if ((int32_t)param_1 <= 122) {
            local_1 = (int32_t)param_1 - 32;
            local_2 = true;
        } else {
            local_2 = false;
        }
    } else {
        local_2 = false;
    }
    if (local_2) return local_1;
    return (int32_t)param_1 == 10 ? 1 : 92;
}

int main(int argc, char **argv)
{
    for (int32_t local_1 = -2; local_1 < 4; local_1++) {
        int32_t local_2 = local_1 * 77 * argc;
        printf("%d %d %d %d\n", widened((uint8_t)local_2, (uint8_t)local_2, (uint16_t)local_2), compared(local_2, local_2, (int64_t)local_2), compared(0xffffffff, local_1, 0x10000000000), cut((uint16_t)local_2));
        printf("%d %ld %d\n", stepped((uint8_t)local_2, local_2), shifted(local_2, local_2, local_1 & 0x3), divided(local_2, 7, 1000));
        printf("%d %f %d\n", assigned((uint8_t)local_2, (uint8_t)local_1), real((float)local_2, local_1, (int64_t)argc), back((double)argc * 1.75, (float)local_1 * 2.5f));
        printf("%d %d %lu\n", chosen(local_1, argc), chosen(argc, local_1), top(0xffffffffffffffff - (int64_t)local_2, -((uint64_t)3 << ((uint32_t)(local_1 + 40)))));
        printf("%d %d %d\n", sized(local_2), letter((uint8_t)local_1 + 98), letter(argc > 1 ? 10 : 65));
    }
    return 16;
}
