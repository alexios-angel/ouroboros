/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, __do_global_dtors_aux, frame_dummy,
   _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static inline bool sborrow32(uint32_t a, uint32_t b) { return ((a ^ b) & (a ^ (a - b))) >> 31 & 1; }

uint64_t FUN_001012e0(int32_t param_1);

uint32_t DAT_00102040[8] = {10, 21, 32, 43, 54, 65, 0xffffffff, 87};

int main(int argc, char **argv)
{
    bool local_2;
    uint64_t local_3;
    int32_t local_4;

    if (argc > 1) {
        uint32_t local_1 = atoi(argv[1]);
        local_2 = local_1 == 0;
        local_3 = (int32_t)(local_1 + 1);
        local_4 = local_1;
    } else {
        local_3 = 11;
        local_4 = 10;
        local_2 = false;
    }
    uint64_t local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint32_t local_8;
    bool local_9;
    uint32_t local_14;
    if (local_2) {
        local_5 = 0;
        local_6 = 0;
        local_7 = 0;
        local_8 = 0;
        local_9 = false;
    } else {
        local_6 = 0;
        bool local_11;
        do {
            if (((uint8_t)local_3 & 0x1) != 0) {
                uint64_t local_10 = local_3 * 3;
                local_3 = local_10 + 1;
                local_6++;
                local_11 = local_10 != 0;
            } else {
                local_3 >>= 1;
                local_6++;
                local_11 = local_3 != 1;
            }
        } while (local_11);
        if (local_4 <= 0) {
            local_9 = (uint32_t)(local_4 % 8) > 7;
            local_5 = 0;
            local_7 = 0;
        } else {
            uint64_t local_12;
            bool local_13;
            if (((uint8_t)local_4 & 0x1) == 0) {
                local_12 = 0;
                local_13 = false;
            } else {
                local_13 = local_4 == 1;
                local_3 = 2;
                local_12 = 1;
            }
            if (local_13) {
                local_7 = 1;
            } else {
                do {
                    local_12 = (uint32_t)(local_12 + 1 + local_3 * 2);
                    local_3 = (uint32_t)local_3 + 2;
                    local_7 = local_12;
                } while ((uint32_t)local_3 != local_4 + 1);
            }
            local_5 = local_4 & 0x7;
            local_9 = false;
        }
        local_8 = local_4;
        local_14 = local_6;
    }
    uint32_t local_15;
    if (local_9) {
        local_15 = 0xffffffff;
        local_7 = 0;
        local_8 = local_4;
    } else {
        local_15 = DAT_00102040[local_5];
        local_14 = local_6;
    }
    uint64_t local_16 = FUN_001012e0(local_8);
    uint32_t local_17 = local_8 * 12;
    uint32_t local_18 = 18;
    uint64_t local_19;
    while (1) {
        local_19 = local_18;
        uint32_t local_20 = local_17 % local_18;
        if (local_20 == 0) break;
        local_17 = local_18;
        local_18 = local_20;
    }
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", (uint32_t)local_19, local_16, local_15, local_7, local_14);
    return 0;
}

uint64_t FUN_001012e0(int32_t param_1)
{
    uint8_t frame_b8[136];

    uint32_t local_1 = param_1 - 1;
    if (param_1 <= 1) return param_1;
    uint32_t local_2 = param_1;
    uint32_t local_3 = param_1 - (local_1 & 0xfffffffe);
    uint64_t local_4 = (uint64_t)frame_b8;
    uint64_t local_5 = 0;
    uint64_t local_10;
    uint32_t local_11;
    bool local_12;
    uint32_t local_13;
    uint64_t local_16;
    uint64_t local_17;
    bool local_18;
    uint64_t local_23;
    bool local_24;
    uint64_t local_30;
    bool local_31;
    uint64_t local_38;
    uint32_t local_39;
    bool local_40;
    uint32_t local_46;
    bool local_47;
    uint32_t local_49;
    uint32_t local_50;
    bool local_51;
    uint32_t local_55;
    uint32_t local_59;
    uint32_t local_60;
    bool local_61;
    uint64_t local_62;
    uint64_t local_63;
    uint64_t local_64;
    uint32_t local_65;
    uint32_t local_66;
    uint32_t local_67;
    uint64_t local_68;
    uint32_t local_69;
    uint64_t local_70;
    uint32_t local_71;
    uint64_t local_72;
    uint32_t local_73;
    uint32_t local_74;
    uint64_t local_75;
    uint64_t local_76;
    uint32_t local_77;
    uint32_t local_78;
    uint32_t local_79;
    bool local_80;
    do {
        if (local_2 != local_3) {
            uint32_t local_6 = local_2 - 2;
            *(uint32_t *)(local_4 + 64) = local_3;
            *(uint32_t *)(local_4 + 84) = local_1 - (local_6 & 0xfffffffe);
            uint64_t local_7 = 0;
            uint64_t local_8 = local_6;
            do {
                uint32_t local_9 = local_1 - 1;
                if (*(uint32_t *)(local_4 + 84) == local_1) {
                    local_10 = local_4;
                    local_11 = local_8;
                    local_12 = false;
                } else {
                    local_13 = local_1 - 2;
                    *(uint64_t *)(local_4 + 48) = local_7;
                    *(uint32_t *)(local_4 + 88) = local_9 - (local_13 & 0xfffffffe);
                    uint64_t local_14 = 0;
                    do {
                        uint32_t local_15 = local_9 - 1;
                        if (*(uint32_t *)(local_4 + 88) == local_9) {
                            local_16 = local_4;
                            local_17 = local_8;
                            local_18 = false;
                        } else {
                            uint32_t local_19 = local_9 - 2;
                            *(uint64_t *)(local_4 + 56) = local_14;
                            *(uint32_t *)(local_4 + 68) = local_19;
                            *(uint32_t *)(local_4 + 92) = local_15 - (local_19 & 0xfffffffe);
                            uint64_t local_20 = 0;
                            uint32_t local_21 = local_8;
                            do {
                                uint32_t local_22 = local_15 - 1;
                                if (*(uint32_t *)(local_4 + 92) == local_15) {
                                    local_23 = local_4;
                                    local_24 = false;
                                } else {
                                    uint32_t local_25 = local_15 - 2;
                                    *(uint64_t *)(local_4 + 72) = local_20;
                                    *(uint32_t *)(local_4 + 80) = local_25;
                                    uint32_t local_26 = local_21;
                                    uint64_t local_27 = local_22 - (local_25 & 0xfffffffe);
                                    uint64_t local_28 = 0;
                                    do {
                                        uint32_t local_29 = local_22 - 1;
                                        if (local_22 == (uint32_t)local_27) {
                                            local_21 = local_26;
                                            local_30 = local_4;
                                            local_31 = false;
                                        } else {
                                            uint32_t local_32 = local_22 - 2;
                                            uint64_t local_33 = local_29 - (local_32 & 0xfffffffe);
                                            uint64_t local_34 = 0;
                                            uint32_t local_35 = local_13;
                                            uint32_t local_36 = local_32;
                                            do {
                                                uint32_t local_37 = local_29 - 1;
                                                if (local_29 == (uint32_t)local_33) {
                                                    local_30 = local_4;
                                                    local_38 = local_27;
                                                    local_13 = local_35;
                                                    local_39 = local_36;
                                                    local_40 = false;
                                                } else {
                                                    uint32_t local_41 = local_29 - 2;
                                                    *(uint32_t *)(local_4 + 16) = local_29 - 4;
                                                    *(uint32_t *)(local_4 + 40) = local_37 - (local_41 & 0xfffffffe);
                                                    uint32_t local_42 = local_29 - 3;
                                                    uint64_t local_43 = 0;
                                                    uint32_t local_44 = local_29 - 5;
                                                    uint32_t local_45 = local_41;
                                                    do {
                                                        if (local_37 == *(uint32_t *)(local_4 + 40)) {
                                                            local_30 = local_4;
                                                            local_38 = local_27;
                                                            local_46 = local_45;
                                                            local_47 = false;
                                                        } else {
                                                            *(uint32_t *)(local_4 + 32) = local_37;
                                                            *(uint64_t *)(local_4 + 24) = local_5;
                                                            uint32_t local_48 = *(uint32_t *)(local_4 + 16);
                                                            *(uint32_t *)(local_4 + 36) = local_35;
                                                            *(uint32_t *)(local_4 + 20) = local_37 - 4 - (local_42 & 0xfffffffe);
                                                            *(uint64_t *)(local_4 + 8) = 0;
                                                            *(uint32_t *)(local_4 + 44) = local_37 - 6 - (local_48 & 0xfffffffe);
                                                            if (*(uint32_t *)(local_4 + 20) == local_44) {
                                                                local_49 = local_26;
                                                                local_50 = local_36;
                                                                local_51 = false;
                                                            } else {
                                                                local_49 = local_26;
                                                                uint32_t local_52 = local_44 + 2;
                                                                uint64_t local_53 = 0;
                                                                local_50 = local_36;
                                                                uint32_t local_54 = local_33;
                                                                local_55 = local_44;
                                                                uint32_t local_56 = local_45;
                                                                do {
                                                                    *(uint32_t *)(local_4 + 124) = local_56;
                                                                    uint32_t local_57 = local_52 - 2;
                                                                    *(uint32_t *)(local_4 + 120) = local_49;
                                                                    *(uint32_t *)(local_4 + 116) = local_50;
                                                                    *(uint32_t *)(local_4 + 112) = local_44;
                                                                    *(uint32_t *)(local_4 + 108) = local_55;
                                                                    *(uint32_t *)(local_4 + 104) = local_54;
                                                                    *(uint64_t *)(local_4 + 96) = local_43;
                                                                    uint64_t local_58 = FUN_001012e0(local_52 - 1);
                                                                    local_43 = *(uint64_t *)(local_4 + 96);
                                                                    local_54 = *(uint32_t *)(local_4 + 104);
                                                                    local_53 += local_58;
                                                                    local_55 = *(uint32_t *)(local_4 + 108);
                                                                    local_59 = *(uint32_t *)(local_4 + 112);
                                                                    local_50 = *(uint32_t *)(local_4 + 116);
                                                                    local_49 = *(uint32_t *)(local_4 + 120);
                                                                    local_56 = *(uint32_t *)(local_4 + 124);
                                                                    if (local_52 != 3 && sborrow32(local_57, 1) == ((int32_t)(local_52 - 3) < 0)) {
                                                                        local_44 = local_59;
                                                                        local_60 = 0;
                                                                        local_61 = true;
                                                                    } else {
                                                                        *(uint64_t *)(local_4 + 8) += (local_59 & 0x1) + local_53;
                                                                        local_44 = local_59 - 2;
                                                                        if (*(uint32_t *)(local_4 + 44) == local_44) {
                                                                            local_60 = 2;
                                                                            local_61 = false;
                                                                        } else if (*(uint32_t *)(local_4 + 20) != local_44) {
                                                                            local_60 = 0;
                                                                            local_61 = true;
                                                                        } else {
                                                                            local_60 = 1;
                                                                            local_61 = false;
                                                                        }
                                                                        local_57 = local_59;
                                                                        local_53 = 0;
                                                                    }
                                                                    local_52 = local_57;
                                                                    local_62 = local_4;
                                                                    local_63 = local_43;
                                                                    local_64 = local_54;
                                                                    local_65 = local_50;
                                                                    local_66 = local_49;
                                                                    local_67 = local_56;
                                                                    local_33 = local_54;
                                                                    local_45 = local_56;
                                                                } while (local_61);
                                                                switch (local_60) {
                                                                case 1:
                                                                    local_51 = false;
                                                                    break;
                                                                default:
                                                                    local_68 = (int64_t)(int32_t)(local_59 + 1) + *(uint64_t *)(local_62 + 8);
                                                                    local_69 = *(uint32_t *)(local_62 + 32);
                                                                    local_70 = *(uint64_t *)(local_62 + 24);
                                                                    local_71 = *(uint32_t *)(local_62 + 36);
                                                                    local_51 = true;
                                                                }
                                                                local_44 = local_55;
                                                            }
                                                            if (local_51) {
                                                                local_72 = local_68;
                                                                local_73 = local_69;
                                                                local_26 = local_66;
                                                                local_4 = local_62;
                                                                local_5 = local_70;
                                                                local_43 = local_63;
                                                                local_33 = local_64;
                                                                local_44 = local_55;
                                                                local_45 = local_67;
                                                                local_35 = local_71;
                                                                local_36 = local_65;
                                                            } else {
                                                                local_72 = *(uint64_t *)(local_4 + 8) + 1;
                                                                local_73 = *(uint32_t *)(local_4 + 32);
                                                                local_26 = local_49;
                                                                local_5 = *(uint64_t *)(local_4 + 24);
                                                                local_35 = *(uint32_t *)(local_4 + 36);
                                                                local_36 = local_50;
                                                            }
                                                            *(uint32_t *)(local_4 + 16) -= 2;
                                                            local_43 += local_72;
                                                            local_47 = local_73 != 3;
                                                            local_42 -= 2;
                                                            local_74 = local_73 - 2;
                                                            local_75 = local_4;
                                                            local_44 -= 2;
                                                            local_30 = local_4;
                                                            local_38 = (uint32_t)local_27;
                                                            local_27 = (uint32_t)local_27;
                                                            local_46 = local_45;
                                                        }
                                                        local_37 = local_74;
                                                        local_4 = local_75;
                                                    } while (local_47);
                                                    local_34 += local_43 + 1;
                                                    local_40 = local_46 != 1;
                                                    local_4 = local_30;
                                                    local_27 = local_38;
                                                    local_76 = local_33;
                                                    local_13 = local_35;
                                                    local_39 = local_36;
                                                }
                                                local_29 = local_46;
                                                local_33 = local_76;
                                            } while (local_40);
                                            local_28 += local_34 + 1;
                                            local_31 = local_39 != 1;
                                            local_4 = local_30;
                                            local_21 = local_26;
                                        }
                                        local_27 = local_38;
                                        local_22 = local_39;
                                    } while (local_31);
                                    local_77 = *(uint32_t *)(local_30 + 80);
                                    local_20 = *(uint64_t *)(local_30 + 72) + (local_28 + 1);
                                    local_24 = local_77 != 1;
                                    local_23 = local_30;
                                }
                                local_4 = local_30;
                                local_15 = local_77;
                            } while (local_24);
                            local_78 = *(uint32_t *)(local_23 + 68);
                            local_14 = *(uint64_t *)(local_23 + 56) + (local_20 + 1);
                            local_18 = local_78 != 1;
                            local_8 = local_21;
                            local_16 = local_23;
                            local_17 = local_21;
                        }
                        local_9 = local_78;
                        local_4 = local_23;
                    } while (local_18);
                    local_7 = *(uint64_t *)(local_16 + 48) + (local_14 + 1);
                    local_12 = local_13 != 1;
                    local_8 = local_17;
                    local_10 = local_16;
                    local_11 = local_17;
                }
                local_1 = local_13;
                local_4 = local_16;
            } while (local_12);
            local_79 = *(uint32_t *)(local_10 + 64);
            local_5 += local_7 + 1;
            local_80 = local_11 != 1;
            local_4 = local_10;
            local_1 = local_11 - 1;
        } else {
            local_80 = false;
        }
        local_2 = local_11;
        local_3 = local_79;
    } while (local_80);
    return local_5 + 1;
}
