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
        if ((uint32_t)(local_2 % 3) != 1) {
            if (local_2 > 20) break;
            local_1 += local_2;
        }
    }
    int32_t local_3;
    while (1) {
        local_3 = local_1 - 1;
        if (local_1 < 10) break;
        local_1 = local_3;
    }
    while (1) {
        int32_t local_4 = param_1 - 1;
        if (param_1 == 0) break;
        local_3 += local_4;
        param_1 = local_4;
    }
    do {
        local_3 = ((local_3 & 0x1) != 0 ? local_3 : (uint32_t)(local_3 / 2)) - 1;
    } while (local_3 > 100);
    return local_3;
}

int32_t cased(uint32_t param_1)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;

    switch (param_1) {
    case 0:
        local_3 = 0xffffffff;
        local_2 = 1;
        break;
    case 97:
        local_2 = 2;
        break;
    case 98:
        local_2 = 2;
        break;
    case 99:
        local_2 = 2;
        break;
    case 100:
        local_2 = 2;
        break;
    case 101:
        local_2 = 2;
        break;
    case 102:
        local_2 = 2;
        break;
    case 5:
        local_2 = 3;
        break;
    case -2:
        local_2 = 4;
        break;
    case 7:
        local_2 = 4;
        break;
    default:
        local_1 = 99;
        local_2 = 0;
    }
    uint32_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    switch (local_2) {
    case 0:
        local_4 = local_1;
        local_5 = 0;
        break;
    case 1:
        local_5 = 1;
        break;
    case 2:
        local_6 = 0xffffffa9;
        local_5 = 2;
        break;
    case 3:
        local_6 = 0;
        local_5 = 2;
        break;
    default:
        local_4 = 1;
        local_5 = 0;
    }
    uint32_t local_7;
    bool local_8;
    switch (local_5) {
    case 0:
        local_7 = local_4;
        local_8 = false;
        break;
    case 1:
        local_8 = true;
        break;
    default:
        local_7 = local_6 + param_1;
        local_8 = false;
    }
    if (local_8) return local_3;
    switch (local_7 & 0x1) {
    case 1:
        return local_7 * 2;
    default:
        return local_7;
    }
}

int32_t scanned(uint8_t *param_1)
{
    uint32_t local_1 = 0;
    uint32_t local_2 = 0;
    uint32_t local_3;
    bool local_4;
    uint32_t local_5;
    while (*param_1 != 0) {
        switch ((int32_t)(int8_t)*param_1) {
        case 40:
            local_5 = local_2 + 1;
            local_4 = true;
            break;
        case 41:
            local_5 = local_2 != 0 ? local_2 - 1 : local_2;
            local_4 = true;
            break;
        case 32:
            local_3 = local_1;
            local_4 = false;
            break;
        default:
            local_3 = local_1 + local_2;
            local_4 = false;
        }
        if (local_4) {
            local_2 = local_5;
        } else {
            local_1 = local_3 + 1;
        }
        param_1++;
    }
    return local_1 * 10 + local_2;
}

void copied(uint8_t *param_1, uint8_t *param_2, int32_t param_3)
{
    uint32_t local_1 = (int32_t)(param_3 + 3) / 4;
    bool local_2;
    uint32_t local_3;
    switch ((uint32_t)(param_3 % 4)) {
    case 0:
        local_3 = 3;
        local_2 = true;
        break;
    case 3:
        local_3 = 2;
        local_2 = true;
        break;
    case 2:
        local_3 = 1;
        local_2 = true;
        break;
    case 1:
        local_3 = 0;
        local_2 = true;
        break;
    default:
        local_2 = false;
    }
    if (local_2) {
        uint32_t local_4 = local_1;
        uint8_t *local_5 = param_2;
        uint8_t *local_6 = param_1;
        uint32_t local_7 = local_1;
        uint8_t *local_8 = param_2;
        uint8_t *local_9 = param_1;
        uint32_t local_10 = local_1;
        uint8_t *local_11 = param_2;
        uint8_t *local_12 = param_1;
        bool local_13;
        uint32_t local_15;
        do {
            switch (local_3) {
            case 0:
                {
                    *param_1 = *param_2;
                    int32_t local_14 = local_1 - 1;
                    local_13 = local_14 > 0;
                    local_15 = local_14;
                    local_11 = param_2 + 1;
                    local_12 = param_1 + 1;
                    local_3 = 3;
                    break;
                }
            case 1:
                *local_6 = *local_5;
                param_2 = local_5 + 1;
                param_1 = local_6 + 1;
                local_3 = 0;
                local_13 = true;
                break;
            case 2:
                *local_9 = *local_8;
                local_5 = local_8 + 1;
                local_6 = local_9 + 1;
                local_3 = 1;
                local_13 = true;
                break;
            default:
                *local_12 = *local_11;
                local_8 = local_11 + 1;
                local_9 = local_12 + 1;
                local_3 = 2;
                local_13 = true;
            }
            local_1 = local_4;
            local_4 = local_7;
            local_7 = local_10;
            local_10 = local_15;
        } while (local_13);
    }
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
    int32_t local_4;
    for (int32_t local_2 = 0; local_2 < param_2; local_2++) {
        int32_t local_3 = param_1[local_2];
        if (local_3 == 0) return local_1;
        while (1) {
            if (local_3 > 9) {
                local_4 = local_3 - 10;
                if (local_3 == 15) break;
                if (local_3 != 17) {
                    local_3 = local_4;
                    continue;
                }
            } else {
                local_4 = local_3;
            }
            local_1 += local_4;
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
