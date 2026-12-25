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
            } else {
                local_2 >>= 1;
            }
            local_3++;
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
    /* not structured: a jump leaves several loops or passes what comes next */
    uint32_t local_1 = param_1 - 1;
    if (param_1 <= 1) return param_1;
    int32_t local_2 = param_1;
    uint32_t local_3 = local_1;
    uint64_t local_4 = 0;
    uint64_t local_40;
    uint64_t local_44;
    while (local_2 != param_1 - (local_1 & 0xfffffffe)) {
        uint32_t local_5 = local_2 - 2;
        uint32_t local_6 = local_3;
        uint64_t local_7 = 0;
        uint32_t local_8 = local_5;
        while (1) {
            uint32_t local_9 = local_6 - 1;
            if (local_3 - (local_5 & 0xfffffffe) == local_6) {
                local_2 = local_8;
                break;
            }
            uint32_t local_10 = local_6 - 2;
            uint32_t local_11 = local_9;
            uint64_t local_12 = 0;
            local_6 = local_10;
            while (local_9 - (local_10 & 0xfffffffe) != local_11) {
                uint32_t local_13 = local_11 - 1;
                uint32_t local_14 = local_11 - 2;
                uint32_t local_15 = local_13;
                uint64_t local_16 = 0;
                uint32_t local_17 = local_8;
                while (local_13 - (local_14 & 0xfffffffe) != local_15) {
                    uint32_t local_18 = local_15 - 1;
                    uint32_t local_19 = local_15 - 2;
                    uint32_t local_20 = local_17;
                    uint32_t local_21 = local_18 - (local_19 & 0xfffffffe);
                    uint64_t local_22 = 0;
                    while (1) {
                        uint32_t local_23 = local_18 - 1;
                        if (local_18 == local_21) {
                            local_17 = local_20;
                            break;
                        }
                        uint32_t local_24 = local_18 - 2;
                        uint32_t local_25 = local_23 - (local_24 & 0xfffffffe);
                        uint64_t local_26 = 0;
                        uint32_t local_27 = local_6;
                        uint32_t local_28 = local_24;
                        while (1) {
                            uint32_t local_29 = local_23 - 1;
                            if (local_23 == local_25) {
                                local_6 = local_27;
                                local_18 = local_28;
                                break;
                            }
                            uint32_t local_30 = local_23 - 2;
                            uint32_t local_31 = local_23 - 3;
                            uint32_t local_32 = local_29;
                            uint64_t local_33 = 0;
                            int32_t local_34 = local_23 - 5;
                            uint32_t local_35 = local_30;
                            uint32_t local_36 = local_23 - 4;
                            while (1) {
                                if (local_32 == local_29 - (local_30 & 0xfffffffe)) {
                                    local_23 = local_35;
                                    break;
                                }
                                uint32_t local_37 = local_32 - 4 - (local_31 & 0xfffffffe);
                                if (local_37 != local_34) {
                                    int32_t local_38 = local_34;
                                    int32_t local_39 = local_34 + 2;
                                    local_40 = 0;
                                    while (1) {
                                        uint64_t local_41 = 0;
                                        do {
                                            uint64_t local_42 = FUN_001012e0(local_39 - 1);
                                            local_39 -= 2;
                                            local_41 += local_42;
                                        } while (local_39 > 1);
                                        local_40 += (local_38 & 0x1) + local_41;
                                        int32_t local_43 = local_38 - 2;
                                        if (local_32 - 6 - (local_36 & 0xfffffffe) == local_43) break;
                                        if (local_37 == local_43) {
                                            local_25 = local_25;
                                            local_35 = local_35;
                                            goto L1;
                                        }
                                        local_39 = local_38;
                                        local_38 = local_43;
                                    }
                                    local_44 = (int64_t)(int32_t)(local_38 + 1) + local_40;
                                    local_20 = local_20;
                                    local_25 = local_25;
                                    local_35 = local_35;
                                    local_27 = local_27;
                                    local_28 = local_28;
                                    goto L2;
                                }
                                local_40 = 0;
                            L1:
                                local_44 = local_40 + 1;
                                local_20 = local_20;
                                local_27 = local_27;
                                local_28 = local_28;
                            L2:
                                local_31 -= 2;
                                uint32_t local_45 = local_32 - 2;
                                local_21 = local_21;
                                local_33 += local_44;
                                local_34 -= 2;
                                local_36 -= 2;
                                if (local_32 == 3) {
                                    local_23 = local_35;
                                    break;
                                }
                                local_32 = local_45;
                            }
                            local_26 += local_33 + 1;
                            if (local_23 == 1) {
                                local_6 = local_27;
                                local_18 = local_28;
                                break;
                            }
                        }
                        local_22 += local_26 + 1;
                        if (local_18 == 1) {
                            local_17 = local_20;
                            break;
                        }
                    }
                    local_16 += local_22 + 1;
                    if (local_15 == 3) break;
                    local_15 = local_19;
                }
                local_12 += local_16 + 1;
                local_8 = local_17;
                if (local_11 == 3) break;
                local_11 = local_14;
            }
            local_7 += local_12 + 1;
            if (local_6 == 1) {
                local_2 = local_8;
                break;
            }
        }
        local_4 += local_7 + 1;
        if (local_2 == 1) break;
        local_3 = local_2 - 1;
    }
    return local_4 + 1;
}
