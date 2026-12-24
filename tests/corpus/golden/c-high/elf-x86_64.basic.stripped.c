/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, __do_global_dtors_aux, frame_dummy,
   _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint64_t FUN_001012e0(int32_t param_1);

uint32_t DAT_00102040[8] = {10, 21, 32, 43, 54, 65, 0xffffffff, 87};

int main(int argc, char **argv)
{
    int32_t local_1;

    if (argc > 1) {
        local_1 = atoi(argv[1]);
    } else {
        local_1 = 10;
    }
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    if (local_1 != 0) {
        uint64_t local_2 = (int32_t)(local_1 + 1);
        local_3 = 0;
        do {
            if (((uint8_t)local_2 & 0x1) != 0) {
                local_2 = local_2 * 3 + 1;
                local_3++;
            } else {
                local_2 >>= 1;
                local_3++;
            }
        } while (local_2 != 1);
        if (local_1 <= 0) {
            local_4 = 0;
            local_5 = 0;
        } else {
            uint64_t local_6;
            if (((uint8_t)local_1 & 0x1) == 0) {
                local_6 = 0;
            } else {
                local_2 = 2;
                local_6 = 1;
            }
            if (local_1 == 1) {
                local_5 = 1;
            } else {
                do {
                    local_6 = (uint32_t)(local_6 + 1 + local_2 * 2);
                    local_2 = (uint32_t)local_2 + 2;
                } while ((uint32_t)local_2 != local_1 + 1);
                local_5 = local_6;
            }
            local_4 = local_1 & 0x7;
        }
    } else {
        local_4 = 0;
        local_3 = 0;
        local_5 = 0;
    }
    uint32_t local_7 = (uint32_t)(local_1 % 8) <= 7 ? DAT_00102040[local_4] : 0xffffffff;
    uint64_t local_8 = FUN_001012e0(local_1);
    uint32_t local_9 = local_1 * 12;
    uint32_t local_10 = 18;
    uint32_t local_11;
    while ((local_11 = local_9 % local_10) != 0) {
        local_9 = local_10;
        local_10 = local_11;
    }
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", local_10, local_8, local_7, local_5, local_3);
    return 0;
}

uint64_t FUN_001012e0(int32_t param_1)
{
    uint8_t frame_b8[136];

    /* not structured: a jump leaves several loops or passes what comes next */
    uint32_t local_1 = param_1 - 1;
    if (param_1 <= 1) return param_1;
    uint32_t local_2 = param_1 - (local_1 & 0xfffffffe);
    uint64_t local_3 = (uint64_t)frame_b8;
    uint64_t local_4 = 0;
    uint32_t local_32;
    uint32_t local_35;
    int32_t local_37;
    uint64_t local_41;
    uint32_t local_42;
    while (param_1 != local_2) {
        uint32_t local_5 = param_1 - 2;
        *(uint32_t *)(local_3 + 64) = local_2;
        *(uint32_t *)(local_3 + 84) = local_1 - (local_5 & 0xfffffffe);
        uint64_t local_6 = 0;
        uint32_t local_7 = local_5;
        while (1) {
            uint32_t local_8 = local_1 - 1;
            if (*(uint32_t *)(local_3 + 84) == local_1) {
                param_1 = local_7;
                break;
            }
            local_1 -= 2;
            *(uint64_t *)(local_3 + 48) = local_6;
            *(uint32_t *)(local_3 + 88) = local_8 - (local_1 & 0xfffffffe);
            uint64_t local_9 = 0;
            while (*(uint32_t *)(local_3 + 88) != local_8) {
                uint32_t local_10 = local_8 - 1;
                uint32_t local_11 = local_8 - 2;
                *(uint64_t *)(local_3 + 56) = local_9;
                *(uint32_t *)(local_3 + 68) = local_11;
                *(uint32_t *)(local_3 + 92) = local_10 - (local_11 & 0xfffffffe);
                uint64_t local_12 = 0;
                uint32_t local_13 = local_7;
                while (*(uint32_t *)(local_3 + 92) != local_10) {
                    uint32_t local_14 = local_10 - 1;
                    uint32_t local_15 = local_10 - 2;
                    *(uint64_t *)(local_3 + 72) = local_12;
                    *(uint32_t *)(local_3 + 80) = local_15;
                    uint32_t local_16 = local_13;
                    uint32_t local_17 = local_14 - (local_15 & 0xfffffffe);
                    uint64_t local_18 = 0;
                    while (1) {
                        uint32_t local_19 = local_14 - 1;
                        if (local_14 == local_17) {
                            local_13 = local_16;
                            break;
                        }
                        uint32_t local_20 = local_14 - 2;
                        uint32_t local_21 = local_19 - (local_20 & 0xfffffffe);
                        uint64_t local_22 = 0;
                        uint32_t local_23 = local_1;
                        uint32_t local_24 = local_20;
                        while (1) {
                            uint32_t local_25 = local_19 - 1;
                            if (local_19 == local_21) {
                                local_1 = local_23;
                                local_14 = local_24;
                                break;
                            }
                            uint32_t local_26 = local_19 - 2;
                            *(uint32_t *)(local_3 + 16) = local_19 - 4;
                            *(uint32_t *)(local_3 + 40) = local_25 - (local_26 & 0xfffffffe);
                            uint32_t local_27 = local_19 - 3;
                            uint64_t local_28 = 0;
                            int32_t local_29 = local_19 - 5;
                            uint32_t local_30 = local_26;
                            while (1) {
                                if (local_25 == *(uint32_t *)(local_3 + 40)) {
                                    local_19 = local_30;
                                    break;
                                }
                                *(uint32_t *)(local_3 + 32) = local_25;
                                *(uint64_t *)(local_3 + 24) = local_4;
                                uint32_t local_31 = *(uint32_t *)(local_3 + 16);
                                *(uint32_t *)(local_3 + 36) = local_23;
                                *(uint32_t *)(local_3 + 20) = local_25 - 4 - (local_27 & 0xfffffffe);
                                *(uint64_t *)(local_3 + 8) = 0;
                                *(uint32_t *)(local_3 + 44) = local_25 - 6 - (local_31 & 0xfffffffe);
                                if (*(uint32_t *)(local_3 + 20) != local_29) {
                                    local_32 = local_16;
                                    int32_t local_33 = local_29 + 2;
                                    uint64_t local_34 = 0;
                                    local_35 = local_24;
                                    uint32_t local_36 = local_21;
                                    local_37 = local_29;
                                    uint32_t local_38 = local_30;
                                    while (1) {
                                        *(uint32_t *)(local_3 + 124) = local_38;
                                        int32_t local_39 = local_33 - 2;
                                        *(uint32_t *)(local_3 + 120) = local_32;
                                        *(uint32_t *)(local_3 + 116) = local_35;
                                        *(uint32_t *)(local_3 + 112) = local_29;
                                        *(uint32_t *)(local_3 + 108) = local_37;
                                        *(uint32_t *)(local_3 + 104) = local_36;
                                        *(uint64_t *)(local_3 + 96) = local_28;
                                        uint64_t local_40 = FUN_001012e0(local_33 - 1);
                                        local_28 = *(uint64_t *)(local_3 + 96);
                                        local_36 = *(uint32_t *)(local_3 + 104);
                                        local_34 += local_40;
                                        local_37 = *(uint32_t *)(local_3 + 108);
                                        local_33 = *(uint32_t *)(local_3 + 112);
                                        local_35 = *(uint32_t *)(local_3 + 116);
                                        local_32 = *(uint32_t *)(local_3 + 120);
                                        local_38 = *(uint32_t *)(local_3 + 124);
                                        if (local_39 > 1) {
                                            local_29 = local_33;
                                            local_33 = local_39;
                                        } else {
                                            *(uint64_t *)(local_3 + 8) += (local_33 & 0x1) + local_34;
                                            local_29 = local_33 - 2;
                                            if (*(uint32_t *)(local_3 + 44) == local_29) break;
                                            if (*(uint32_t *)(local_3 + 20) == local_29) {
                                                local_21 = local_36;
                                                local_30 = local_38;
                                                goto L1;
                                            }
                                            local_34 = 0;
                                        }
                                    }
                                    local_41 = (int64_t)(int32_t)(local_33 + 1) + *(uint64_t *)(local_3 + 8);
                                    local_42 = *(uint32_t *)(local_3 + 32);
                                    local_16 = local_32;
                                    local_4 = *(uint64_t *)(local_3 + 24);
                                    local_21 = local_36;
                                    local_30 = local_38;
                                    local_23 = *(uint32_t *)(local_3 + 36);
                                    local_24 = local_35;
                                    goto L2;
                                }
                                local_32 = local_16;
                                local_35 = local_24;
                                local_37 = local_29;
                            L1:
                                local_41 = *(uint64_t *)(local_3 + 8) + 1;
                                local_42 = *(uint32_t *)(local_3 + 32);
                                local_16 = local_32;
                                local_4 = *(uint64_t *)(local_3 + 24);
                                local_23 = *(uint32_t *)(local_3 + 36);
                                local_24 = local_35;
                            L2:
                                *(uint32_t *)(local_3 + 16) -= 2;
                                local_27 -= 2;
                                local_25 = local_42 - 2;
                                local_17 = local_17;
                                local_28 += local_41;
                                local_29 = local_37 - 2;
                                if (local_42 == 3) {
                                    local_19 = local_30;
                                    break;
                                }
                            }
                            local_22 += local_28 + 1;
                            if (local_19 == 1) {
                                local_1 = local_23;
                                local_14 = local_24;
                                break;
                            }
                        }
                        local_18 += local_22 + 1;
                        if (local_14 == 1) {
                            local_13 = local_16;
                            break;
                        }
                    }
                    local_10 = *(uint32_t *)(local_3 + 80);
                    local_12 = *(uint64_t *)(local_3 + 72) + (local_18 + 1);
                    if (local_10 == 1) break;
                }
                local_8 = *(uint32_t *)(local_3 + 68);
                local_9 = *(uint64_t *)(local_3 + 56) + (local_12 + 1);
                local_7 = local_13;
                if (local_8 == 1) break;
            }
            local_6 = *(uint64_t *)(local_3 + 48) + (local_9 + 1);
            if (local_1 == 1) {
                param_1 = local_7;
                break;
            }
        }
        local_2 = *(uint32_t *)(local_3 + 64);
        local_4 += local_6 + 1;
        if (param_1 == 1) break;
        local_1 = param_1 - 1;
    }
    return local_4 + 1;
}
