/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

uint8_t text_2[16];
uint32_t numbers[6] = {4, 15, 27, 38, 0, 6};

int32_t looped(int32_t param_1)
{
    int32_t local_1 = 0;
    for (int32_t local_2 = 0; local_2 < param_1; local_2++) {
        if ((uint32_t)(local_2 % 3) == 1) continue;
        if (local_2 > 20) break;
        local_1 += local_2;
    }
    int32_t local_3;
    while (1) {
        local_3 = local_1 - 1;
        if (local_1 < 10) break;
        local_1 = local_3;
    }
    while (param_1 - 1 != 0xffffffff) {
        local_3 += param_1 - 1;
        param_1--;
    }
    do {
        local_3 = ((local_3 & 0x1) != 0 ? local_3 : (uint32_t)(local_3 / 2)) - 1;
    } while (local_3 > 100);
    return local_3;
}

int32_t cased(int32_t param_1)
{
    uint32_t local_1 = 0;
    uint32_t local_2;
    switch (param_1) {
    case 0:
        return 0xffffffff;
    case 97:
    case 98:
    case 99:
    case 100:
    case 101:
    case 102:
        local_1 = 0xffffffa9;
    case 5:
        local_2 = local_1 + param_1;
        break;
    case -2:
    case 7:
        local_2 = 1;
        break;
    default:
        local_2 = 99;
    }
    switch (local_2 & 0x1) {
    case 1:
        return local_2 * 2;
    default:
        return local_2;
    }
}

int32_t scanned(uint8_t *param_1)
{
    /* not structured: a jump leaves several loops or passes what comes next */
    uint32_t local_1 = 0;
    uint32_t local_2 = 0;
    while (*param_1 != 0) {
        switch ((int32_t)(int8_t)*param_1) {
        case 40:
            local_2++;
            goto L1;
        case 41:
            if (local_2 == 0) goto L1;
            local_2--;
            goto L1;
        case 32:
            break;
        default:
            local_1 += local_2;
        }
        local_1++;
    L1:
        param_1++;
    }
    return local_1 * 10 + local_2;
}

void copied(uint8_t *param_1, uint8_t *param_2, int32_t param_3)
{
    int32_t local_1 = (int32_t)(param_3 + 3) / 4;
    bool local_2;
    bool local_3;
    bool local_4;
    switch ((uint32_t)(param_3 % 4)) {
    case 0:
        local_2 = false;
        local_3 = false;
        local_4 = false;
        break;
    case 3:
        local_2 = false;
        local_3 = false;
        local_4 = true;
        break;
    case 2:
        local_2 = false;
        local_3 = true;
        break;
    case 1:
        local_2 = true;
        break;
    default:
        return;
    }
    do {
        if (!local_2) {
            if (!local_3) {
                if (!local_4) {
                    *param_1 = *param_2;
                    param_2++;
                    param_1++;
                }
                *param_1 = *param_2;
                param_2++;
                param_1++;
            }
            *param_1 = *param_2;
            param_2++;
            param_1++;
        }
        *param_1 = *param_2;
        local_2 = false;
        local_3 = false;
        local_4 = false;
        local_1--;
        param_2++;
        param_1++;
    } while (local_1 > 0);
}

int32_t searched(uint32_t param_1)
{
    int32_t local_1 = 0;
    while (1) {
        for (int32_t local_2 = 1; local_2 < 10; local_2++) {
            for (int32_t local_3 = local_2; local_3 < 10; local_3++) {
                if (local_2 * local_3 == param_1) return local_1 * 100 + local_2 * 10 + local_3;
            }
        }
        if (local_1 >= 3) break;
        local_1++;
        param_1++;
    }
    return 0xffffffff;
}

int32_t called(int32_t param_1)
{
    if (param_1 < 2) return param_1;
    return (uint32_t)called(param_1 - 1) + (uint32_t)called(param_1 - 2);
}

void reported(uint32_t param_1)
{
    if ((param_1 & 0x1) != 0) {
        printf("odd ");
        return;
    }
    printf("even ");
}

int32_t left(uint32_t *param_1, int32_t param_2)
{
    uint32_t local_1 = 0;
    for (int32_t local_2 = 0; local_2 < param_2; local_2++) {
        int32_t local_3 = param_1[local_2];
        if (local_3 == 0) return local_1;
        while (1) {
            if (local_3 > 9) {
                if (local_3 == 15) break;
                local_3 -= 10;
                if (local_3 != 7) continue;
            }
            local_1 += local_3;
            break;
        }
    }
    return -local_1;
}

int own_main(int argc, uint64_t *argv)
{
    uint8_t frame_30[16];

    memcpy(frame_30, text_2, 16);
    for (int32_t local_1 = -2; local_1 < 9; local_1++) {
        reported(local_1);
        printf("%d %d %d ", looped(local_1 * local_1 * argc), cased(local_1), searched(local_1 * 11));
        printf("%d %d %d\n", cased(local_1 + 97), called(local_1), left(numbers, local_1));
    }
    copied(frame_30, "trampolines", argc + 7);
    printf("%s %d %d\n", frame_30, scanned("a (b (c) d)"), scanned((uint8_t *)(argc > 1 ? argv[1] : (uint64_t)"()")));
    return (uint32_t)looped(argc) & 0x7;
}

int main(int argc, char **argv)
{
    return own_main((int)argc, (uint64_t *)argv);
}
