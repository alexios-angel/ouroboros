/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static inline int max(int a, int b)
{
    return a > b ? a : b;
}

int32_t worked(uint8_t *param_1, int32_t param_2);

static uint32_t primes_part_1(uint32_t local_2, int32_t local_4)
{
    int32_t local_5 = 2;
    uint32_t local_6;
    while (1) {
        if ((int32_t)(local_5 * local_5) > local_4) {
            local_6 = local_4 > 1;
            break;
        }
        if ((uint32_t)(local_4 % local_5) == 0) {
            local_6 = 0;
            break;
        }
        local_5++;
    }
    if (local_6 != 0) {
        local_2 += local_4;
    }
    return local_2;
}

int32_t primes(int32_t param_1, int32_t param_2)
{
    uint32_t local_2 = 0;
    for (int32_t local_1 = 0; local_1 < param_1; local_1++) {
        for (int32_t local_3 = 0; local_3 < param_2; local_3++) {
            local_2 = primes_part_1(local_2, (int32_t)(local_1 * param_2 + local_3));
        }
    }
    return local_2;
}

static uint8_t * spelled_part_1(uint8_t *param_1, uint32_t *frame_80, int32_t *local_2)
{
    if ((int32_t)(int8_t)*param_1 != 32) {
        for (uint8_t *local_3 = param_1; (int32_t)(int8_t)*local_3 != 0 && (int32_t)(int8_t)*local_3 != 32; local_3++) {
            if ((int32_t)(int8_t)*local_3 >= 97 && (int32_t)(int8_t)*local_3 <= 122) {
                frame_80[(int32_t)((int32_t)(int8_t)*local_3 - 97)]++;
                *local_2 = max(*local_2, (int32_t)frame_80[(int32_t)((int32_t)(int8_t)*local_3 - 97)]);
            }
        }
    }
    while ((int32_t)(int8_t)*param_1 != 0 && (int32_t)(int8_t)*param_1 != 32) {
        param_1++;
    }
    while ((int32_t)(int8_t)*param_1 == 32) {
        param_1++;
    }
    return param_1;
}

int32_t spelled(uint8_t *param_1)
{
    uint32_t frame_80[26];
    int32_t local_2;

    memset(frame_80, 0, 104);
    local_2 = 0;
    while (*param_1 != 0) {
        param_1 = spelled_part_1(param_1, frame_80, &local_2);
    }
    return local_2;
}

void note(uint32_t *param_1, uint32_t param_2)
{
    param_1[2] += param_2 & 0x1;
}

static void widest_part_1(uint32_t *frame_60, int32_t local_4)
{
    if ((uint32_t)(local_4 % 3) == 0) return;
    if (local_4 < (int32_t)frame_60[0]) {
        frame_60[0] = local_4;
    }
    if ((int32_t)frame_60[1] < local_4) {
        frame_60[1] = local_4;
    }
    note(frame_60, local_4);
}

int32_t widest(uint32_t *param_1, int32_t param_2, int32_t param_3)
{
    uint32_t frame_60[3];

    int32_t local_2 = 0;
    for (int32_t local_1 = 0; local_1 < param_3; local_1++) {
        frame_60[0] = 99;
        frame_60[1] = 0xffffff9d;
        frame_60[2] = 0;
        for (int32_t local_3 = 0; local_3 < param_2; local_3++) {
            widest_part_1(frame_60, (int32_t)param_1[(int32_t)(local_1 * param_2 + local_3)]);
        }
        if (frame_60[2] != 0 && local_2 < (int32_t)(frame_60[1] - frame_60[0])) {
            local_2 = frame_60[1] - frame_60[0];
        }
    }
    return local_2;
}

static uint8_t * worked_part_1(uint8_t *param_1, int32_t *param_2)
{
    for (int32_t local_1 = 0; local_1 < 3; local_1++) {
        if (*param_2 >= 1000) continue;
        if ((uint32_t)(*param_2 % 3) != 0) {
            *param_2 = worked(param_1 + 1, *param_2);
        } else {
            *param_2 += 2;
        }
    }
    while ((int32_t)(int8_t)param_1[1] != 0 && (int32_t)(int8_t)*param_1 != 41) {
        param_1++;
    }
    return param_1;
}

int32_t worked(uint8_t *param_1, int32_t param_2)
{
    int32_t local_1 = 0;
    while (*param_1 != 0) {
        switch ((int32_t)(int8_t)*param_1) {
        case 43:
            param_2++;
            break;
        case 42:
            param_2 *= 2;
            break;
        case 40:
            param_1 = worked_part_1(param_1, &param_2);
            break;
        case 41:
            return param_2;
        }
        param_1++;
    }
    return param_2;
}

static uint32_t squares_part_1(int32_t local_1, uint32_t local_2, int32_t local_3, int32_t local_4)
{
    if (local_1 * local_1 + local_3 * local_3 != local_4 * local_4) return local_2;
    for (int32_t local_5 = local_1; local_5 > 1; local_5--) {
        if ((uint32_t)(local_1 % local_5) == 0 && (uint32_t)(local_3 % local_5) == 0 && (uint32_t)(local_4 % local_5) == 0) {
            local_2 += 100;
        }
    }
    local_2++;
    return local_2;
}

int32_t squares(int32_t param_1)
{
    uint32_t local_2 = 0;
    for (int32_t local_1 = 1; local_1 < param_1; local_1++) {
        for (int32_t local_3 = local_1; local_3 < param_1; local_3++) {
            for (int32_t local_4 = local_3; local_4 < param_1; local_4++) {
                local_2 = squares_part_1(local_1, local_2, local_3, local_4);
            }
        }
    }
    return local_2;
}

int32_t first(uint32_t *param_1, int32_t param_2, int32_t param_3, uint32_t param_4)
{
    for (int32_t local_1 = 0; local_1 < param_3; local_1++) {
        for (int32_t local_3 = 0; local_3 < param_2; local_3++) {
            int32_t local_4 = local_1 * param_2 + local_3;
            if (param_1[local_4] != param_4) continue;
            if ((local_3 & 0x1) != 0) return local_4;
            if ((local_1 & 0x1) != 0) break;
        }
    }
    return -1;
}

static int32_t both_part_1(int32_t local_2, int32_t *local_3, int32_t local_5)
{
    if ((local_5 & 0x1) != 0) {
        if (local_2 < local_5) {
            local_2 = local_5 + *local_3;
        }
    } else if (*local_3 < local_5) {
        *local_3 = local_5 + local_2;
    }
    return local_2;
}

int32_t both(uint32_t *param_1, int32_t param_2, int32_t param_3)
{
    int32_t local_3;

    int32_t local_2 = 1;
    local_3 = 0;
    for (int32_t local_1 = 0; local_1 < param_3; local_1++) {
        for (int32_t local_4 = 0; local_4 < param_2; local_4++) {
            local_2 = both_part_1(local_2, &local_3, (int32_t)param_1[(int32_t)(local_1 * param_2 + local_4)]);
        }
    }
    return local_3 * 1000 + local_2;
}

static void checked_part_1(uint32_t *param_1, int32_t param_2, int32_t local_1)
{
    for (int32_t local_2 = local_1 + 1; local_2 < param_2; local_2++) {
        if (param_1[local_1] != param_1[local_2]) continue;
        printf("%d twice\n", param_1[local_1]);
        if (local_2 > 8) {
            exit(3);
        }
    }
}

void checked(uint32_t *param_1, int32_t param_2, int32_t param_3)
{
    for (int32_t local_1 = 0; local_1 < param_2; local_1++) {
        if (param_3 <= (int32_t)param_1[local_1]) {
            checked_part_1(param_1, param_2, local_1);
        }
        printf("%d\n", param_1[local_1]);
    }
}

int main(void)
{
    uint32_t frame_30[12];

    for (int32_t local_1 = 0; local_1 < 12; local_1++) {
        frame_30[local_1] = (uint32_t)((int32_t)(local_1 * 7) % 5) + (uint32_t)(local_1 % 4);
    }
    uint32_t local_2 = primes(5, 7);
    printf("%d %d\n", local_2, spelled("the quick brown fox jumps over the lazy dog"));
    uint32_t local_3 = widest(frame_30, 4, 3);
    printf("%d %d\n", local_3, both(frame_30, 4, 3));
    printf("%d %d\n", first(frame_30, 4, 3, 5), first(frame_30, 4, 3, 9));
    printf("%d %d %d\n", worked("+*(*+(+)+)*+", 3), worked("+(*(++)", 1), squares(21));
    checked(frame_30, 12, 4);
    return 0;
}
