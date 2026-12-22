/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

uint8_t text_2[16];
uint32_t numbers[6] = {4, 15, 27, 38, 0, 6};

int32_t looped(int32_t param_1)
{
    uint32_t local_1 = 0;
    int32_t local_2 = 0;
    uint32_t local_3;
    bool local_4;
    bool local_5;
    uint32_t local_6;
    bool local_7;
    while (1) {
        if (local_2 < param_1) {
            if ((uint32_t)(local_2 % 3) == 1) {
                local_3 = local_1;
                local_4 = false;
            } else if (local_2 > 20) {
                local_4 = true;
            } else {
                local_3 = local_1 + local_2;
                local_4 = false;
            }
            if (local_4) {
                local_5 = false;
            } else {
                local_6 = local_2 + 1;
                local_5 = true;
            }
            local_7 = true;
        } else {
            local_7 = false;
            local_5 = false;
        }
        if (!local_5) break;
        local_1 = local_3;
        local_2 = local_6;
    }
    int32_t local_8 = local_1;
    bool local_9;
    uint32_t local_10;
    bool local_11;
    uint32_t local_12;
    while (1) {
        if (local_7) {
            local_7 = false;
            local_9 = true;
        } else {
            local_10 = local_8 - 1;
            local_9 = local_8 >= 10;
            local_7 = true;
            local_11 = true;
            local_12 = 0xffffffff;
        }
        if (!local_9) break;
        local_8 = local_1;
        local_1 = local_10;
    }
    uint32_t local_13 = param_1;
    while (1) {
        uint32_t local_14 = local_13 + local_12;
        if (local_13 == 0) break;
        local_10 += local_14;
        local_13 = local_14;
    }
    int32_t local_15 = local_10;
    do {
        local_15 = ((local_15 & local_11) != 0 ? local_15 : (uint32_t)(local_15 / 2)) + local_12;
    } while (local_15 > 100);
    return local_15;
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
    uint32_t local_4;
    bool local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint32_t local_8;
    uint32_t local_9;
    bool local_10;
    uint32_t local_11;
    uint32_t local_12;
    bool local_13;
    uint32_t local_14;
    uint32_t local_15;
    do {
        int32_t local_2 = 1;
        do {
            if (local_2 < 10) {
                int32_t local_3 = local_2;
                do {
                    if (local_3 < 10) {
                        if (local_2 * local_3 == param_1) {
                            local_4 = 1;
                            local_5 = false;
                        } else {
                            local_6 = local_3 + 1;
                            local_4 = 0;
                            local_5 = true;
                        }
                    } else {
                        local_4 = 2;
                        local_5 = false;
                    }
                    local_7 = local_3;
                    local_3 = local_6;
                } while (local_5);
                switch (local_4) {
                case 1:
                    local_9 = 1;
                    local_10 = false;
                    break;
                default:
                    local_8 = local_2 + 1;
                    local_9 = 0;
                    local_10 = true;
                }
            } else {
                local_9 = 2;
                local_10 = false;
            }
            local_11 = local_2;
            local_2 = local_8;
        } while (local_10);
        switch (local_9) {
        case 1:
            local_12 = 2;
            local_13 = false;
            break;
        default:
            if (local_1 < 3) {
                param_1++;
                local_12 = 0;
                local_13 = true;
            } else {
                local_12 = 1;
                local_13 = false;
            }
            local_14 = local_1 + 1;
        }
        local_15 = local_1;
        local_1 = local_14;
    } while (local_13);
    switch (local_12) {
    case 1:
        return 0xffffffff;
    default:
        return local_15 * 100 + local_11 * 10 + local_7;
    }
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
    } else {
        printf("even ");
    }
}

int32_t left(uint32_t *param_1, int32_t param_2)
{
    uint32_t local_1 = 0;
    int32_t local_2 = 0;
    uint32_t local_5;
    uint32_t local_6;
    bool local_7;
    uint32_t local_8;
    uint32_t local_9;
    bool local_10;
    uint32_t local_11;
    uint32_t local_12;
    uint32_t local_13;
    bool local_14;
    uint32_t local_15;
    do {
        if (local_2 < param_2) {
            uint32_t local_3 = param_1[local_2];
            if (local_3 != 0) {
                int32_t local_4 = local_3;
                do {
                    if (local_4 > 9) {
                        local_5 = local_4 - 10;
                        if (local_4 == 15) {
                            local_6 = 2;
                            local_7 = false;
                        } else if (local_4 == 17) {
                            local_6 = 1;
                            local_7 = false;
                        } else {
                            local_6 = 0;
                            local_7 = true;
                        }
                    } else {
                        local_6 = 3;
                        local_7 = false;
                    }
                    local_8 = local_4;
                    local_4 = local_5;
                } while (local_7);
                switch (local_6) {
                case 1:
                    local_9 = local_5;
                    local_10 = false;
                    break;
                case 2:
                    local_10 = true;
                    break;
                default:
                    local_9 = local_8;
                    local_10 = false;
                }
                local_11 = local_10 ? local_1 : local_1 + local_9;
                local_12 = local_2 + 1;
                local_13 = 0;
                local_14 = true;
            } else {
                local_13 = 1;
                local_14 = false;
            }
        } else {
            local_13 = 2;
            local_14 = false;
        }
        local_2 = local_12;
        local_15 = local_1;
        local_1 = local_11;
    } while (local_14);
    switch (local_13) {
    case 1:
        return local_15;
    default:
        return -local_15;
    }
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
