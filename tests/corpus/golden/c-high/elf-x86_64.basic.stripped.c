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
    uint32_t local_15;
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
                uint32_t local_14;
                do {
                    local_7 = local_12 + 1 + local_3 * 2;
                    local_12 = local_7;
                    local_14 = (uint32_t)local_3 + 2;
                    local_3 = local_14;
                } while (local_14 != local_4 + 1);
            }
            local_5 = local_4 & 0x7;
            local_9 = false;
        }
        local_8 = local_4;
        local_15 = local_6;
    }
    uint32_t local_16;
    if (local_9) {
        local_16 = 0xffffffff;
        local_7 = 0;
        local_8 = local_4;
    } else {
        local_16 = DAT_00102040[local_5];
        local_15 = local_6;
    }
    uint64_t local_17 = FUN_001012e0(local_8);
    uint32_t local_18 = local_8 * 12;
    uint32_t local_19 = 18;
    uint64_t local_20;
    while (1) {
        local_20 = local_19;
        uint32_t local_21 = local_18 % local_19;
        if (local_21 == 0) break;
        local_18 = local_19;
        local_19 = local_21;
    }
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", (uint32_t)local_20, local_17, local_16, local_7, local_15);
    return 0;
}

uint64_t FUN_001012e0(int32_t param_1)
{
    uint8_t frame_b8[136];

    uint32_t local_1 = param_1 - 1;
    if (param_1 <= 1) return param_1;
    uint32_t local_2 = param_1 - (local_1 & 0xfffffffe);
    uint64_t local_3;
    if (param_1 == local_2) {
        local_3 = 0;
    } else {
        uint32_t local_4 = param_1;
        uint64_t local_5 = (uint64_t)frame_b8;
        local_3 = 0;
        uint64_t local_10;
        bool local_11;
        uint32_t local_12;
        uint64_t local_15;
        uint64_t local_16;
        bool local_17;
        uint64_t local_22;
        bool local_23;
        uint64_t local_29;
        bool local_30;
        uint64_t local_37;
        uint32_t local_38;
        bool local_39;
        uint32_t local_45;
        bool local_46;
        uint32_t local_48;
        uint32_t local_49;
        bool local_50;
        uint32_t local_54;
        uint32_t local_58;
        uint32_t local_59;
        bool local_60;
        uint64_t local_61;
        uint64_t local_62;
        uint64_t local_63;
        uint32_t local_64;
        uint32_t local_65;
        uint32_t local_66;
        uint64_t local_67;
        uint32_t local_68;
        uint64_t local_69;
        uint32_t local_70;
        uint64_t local_71;
        uint32_t local_72;
        uint32_t local_73;
        uint64_t local_74;
        uint64_t local_75;
        uint32_t local_76;
        uint32_t local_77;
        uint32_t local_78;
        do {
            uint32_t local_6 = local_4 - 2;
            *(uint32_t *)(local_5 + 64) = local_2;
            *(uint32_t *)(local_5 + 84) = local_1 - (local_6 & 0xfffffffe);
            uint64_t local_7 = 0;
            uint64_t local_8 = local_6;
            do {
                uint32_t local_9 = local_1 - 1;
                if (*(uint32_t *)(local_5 + 84) == local_1) {
                    local_10 = local_5;
                    local_4 = local_8;
                    local_11 = false;
                } else {
                    local_12 = local_1 - 2;
                    *(uint64_t *)(local_5 + 48) = local_7;
                    *(uint32_t *)(local_5 + 88) = local_9 - (local_12 & 0xfffffffe);
                    uint64_t local_13 = 0;
                    do {
                        uint32_t local_14 = local_9 - 1;
                        if (*(uint32_t *)(local_5 + 88) == local_9) {
                            local_15 = local_5;
                            local_16 = local_8;
                            local_17 = false;
                        } else {
                            uint32_t local_18 = local_9 - 2;
                            *(uint64_t *)(local_5 + 56) = local_13;
                            *(uint32_t *)(local_5 + 68) = local_18;
                            *(uint32_t *)(local_5 + 92) = local_14 - (local_18 & 0xfffffffe);
                            uint64_t local_19 = 0;
                            uint32_t local_20 = local_8;
                            do {
                                uint32_t local_21 = local_14 - 1;
                                if (*(uint32_t *)(local_5 + 92) == local_14) {
                                    local_22 = local_5;
                                    local_23 = false;
                                } else {
                                    uint32_t local_24 = local_14 - 2;
                                    *(uint64_t *)(local_5 + 72) = local_19;
                                    *(uint32_t *)(local_5 + 80) = local_24;
                                    uint32_t local_25 = local_20;
                                    uint64_t local_26 = local_21 - (local_24 & 0xfffffffe);
                                    uint64_t local_27 = 0;
                                    do {
                                        uint32_t local_28 = local_21 - 1;
                                        if (local_21 == (uint32_t)local_26) {
                                            local_20 = local_25;
                                            local_29 = local_5;
                                            local_30 = false;
                                        } else {
                                            uint32_t local_31 = local_21 - 2;
                                            uint64_t local_32 = local_28 - (local_31 & 0xfffffffe);
                                            uint64_t local_33 = 0;
                                            uint32_t local_34 = local_12;
                                            uint32_t local_35 = local_31;
                                            do {
                                                uint32_t local_36 = local_28 - 1;
                                                if (local_28 == (uint32_t)local_32) {
                                                    local_29 = local_5;
                                                    local_37 = local_26;
                                                    local_12 = local_34;
                                                    local_38 = local_35;
                                                    local_39 = false;
                                                } else {
                                                    uint32_t local_40 = local_28 - 2;
                                                    *(uint32_t *)(local_5 + 16) = local_28 - 4;
                                                    *(uint32_t *)(local_5 + 40) = local_36 - (local_40 & 0xfffffffe);
                                                    uint32_t local_41 = local_28 - 3;
                                                    uint64_t local_42 = 0;
                                                    uint32_t local_43 = local_28 - 5;
                                                    uint32_t local_44 = local_40;
                                                    do {
                                                        if (local_36 == *(uint32_t *)(local_5 + 40)) {
                                                            local_29 = local_5;
                                                            local_37 = local_26;
                                                            local_45 = local_44;
                                                            local_46 = false;
                                                        } else {
                                                            *(uint32_t *)(local_5 + 32) = local_36;
                                                            *(uint64_t *)(local_5 + 24) = local_3;
                                                            uint32_t local_47 = *(uint32_t *)(local_5 + 16);
                                                            *(uint32_t *)(local_5 + 36) = local_34;
                                                            *(uint32_t *)(local_5 + 20) = local_36 - 4 - (local_41 & 0xfffffffe);
                                                            *(uint64_t *)(local_5 + 8) = 0;
                                                            *(uint32_t *)(local_5 + 44) = local_36 - 6 - (local_47 & 0xfffffffe);
                                                            if (*(uint32_t *)(local_5 + 20) == local_43) {
                                                                local_48 = local_25;
                                                                local_49 = local_35;
                                                                local_50 = false;
                                                            } else {
                                                                local_48 = local_25;
                                                                uint32_t local_51 = local_43 + 2;
                                                                uint64_t local_52 = 0;
                                                                local_49 = local_35;
                                                                uint32_t local_53 = local_32;
                                                                local_54 = local_43;
                                                                uint32_t local_55 = local_44;
                                                                do {
                                                                    *(uint32_t *)(local_5 + 124) = local_55;
                                                                    uint32_t local_56 = local_51 - 2;
                                                                    *(uint32_t *)(local_5 + 120) = local_48;
                                                                    *(uint32_t *)(local_5 + 116) = local_49;
                                                                    *(uint32_t *)(local_5 + 112) = local_43;
                                                                    *(uint32_t *)(local_5 + 108) = local_54;
                                                                    *(uint32_t *)(local_5 + 104) = local_53;
                                                                    *(uint64_t *)(local_5 + 96) = local_42;
                                                                    uint64_t local_57 = FUN_001012e0(local_51 - 1);
                                                                    local_42 = *(uint64_t *)(local_5 + 96);
                                                                    local_53 = *(uint32_t *)(local_5 + 104);
                                                                    local_52 += local_57;
                                                                    local_54 = *(uint32_t *)(local_5 + 108);
                                                                    local_58 = *(uint32_t *)(local_5 + 112);
                                                                    local_49 = *(uint32_t *)(local_5 + 116);
                                                                    local_48 = *(uint32_t *)(local_5 + 120);
                                                                    local_55 = *(uint32_t *)(local_5 + 124);
                                                                    if (local_51 != 3 && sborrow32(local_56, 1) == ((int32_t)(local_51 - 3) < 0)) {
                                                                        local_43 = local_58;
                                                                        local_59 = 0;
                                                                        local_60 = true;
                                                                    } else {
                                                                        *(uint64_t *)(local_5 + 8) += (local_58 & 0x1) + local_52;
                                                                        local_43 = local_58 - 2;
                                                                        if (*(uint32_t *)(local_5 + 44) == local_43) {
                                                                            local_59 = 2;
                                                                            local_60 = false;
                                                                        } else if (*(uint32_t *)(local_5 + 20) != local_43) {
                                                                            local_59 = 0;
                                                                            local_60 = true;
                                                                        } else {
                                                                            local_59 = 1;
                                                                            local_60 = false;
                                                                        }
                                                                        local_56 = local_58;
                                                                        local_52 = 0;
                                                                    }
                                                                    local_51 = local_56;
                                                                    local_61 = local_5;
                                                                    local_62 = local_42;
                                                                    local_63 = local_53;
                                                                    local_64 = local_49;
                                                                    local_65 = local_48;
                                                                    local_66 = local_55;
                                                                    local_32 = local_53;
                                                                    local_44 = local_55;
                                                                } while (local_60);
                                                                switch (local_59) {
                                                                case 1:
                                                                    local_50 = false;
                                                                    break;
                                                                default:
                                                                    local_67 = (int64_t)(int32_t)(local_58 + 1) + *(uint64_t *)(local_61 + 8);
                                                                    local_68 = *(uint32_t *)(local_61 + 32);
                                                                    local_69 = *(uint64_t *)(local_61 + 24);
                                                                    local_70 = *(uint32_t *)(local_61 + 36);
                                                                    local_50 = true;
                                                                }
                                                                local_43 = local_54;
                                                            }
                                                            if (local_50) {
                                                                local_71 = local_67;
                                                                local_72 = local_68;
                                                                local_25 = local_65;
                                                                local_5 = local_61;
                                                                local_3 = local_69;
                                                                local_42 = local_62;
                                                                local_32 = local_63;
                                                                local_43 = local_54;
                                                                local_44 = local_66;
                                                                local_34 = local_70;
                                                                local_35 = local_64;
                                                            } else {
                                                                local_71 = *(uint64_t *)(local_5 + 8) + 1;
                                                                local_72 = *(uint32_t *)(local_5 + 32);
                                                                local_25 = local_48;
                                                                local_3 = *(uint64_t *)(local_5 + 24);
                                                                local_34 = *(uint32_t *)(local_5 + 36);
                                                                local_35 = local_49;
                                                            }
                                                            *(uint32_t *)(local_5 + 16) -= 2;
                                                            local_42 += local_71;
                                                            local_46 = local_72 != 3;
                                                            local_41 -= 2;
                                                            local_73 = local_72 - 2;
                                                            local_74 = local_5;
                                                            local_43 -= 2;
                                                            local_29 = local_5;
                                                            local_37 = (uint32_t)local_26;
                                                            local_26 = (uint32_t)local_26;
                                                            local_45 = local_44;
                                                        }
                                                        local_36 = local_73;
                                                        local_5 = local_74;
                                                    } while (local_46);
                                                    local_33 += local_42 + 1;
                                                    local_39 = local_45 != 1;
                                                    local_5 = local_29;
                                                    local_26 = local_37;
                                                    local_75 = local_32;
                                                    local_12 = local_34;
                                                    local_38 = local_35;
                                                }
                                                local_28 = local_45;
                                                local_32 = local_75;
                                            } while (local_39);
                                            local_27 += local_33 + 1;
                                            local_30 = local_38 != 1;
                                            local_5 = local_29;
                                            local_20 = local_25;
                                        }
                                        local_26 = local_37;
                                        local_21 = local_38;
                                    } while (local_30);
                                    local_76 = *(uint32_t *)(local_29 + 80);
                                    local_19 = *(uint64_t *)(local_29 + 72) + (local_27 + 1);
                                    local_23 = local_76 != 1;
                                    local_22 = local_29;
                                }
                                local_5 = local_29;
                                local_14 = local_76;
                            } while (local_23);
                            local_77 = *(uint32_t *)(local_22 + 68);
                            local_13 = *(uint64_t *)(local_22 + 56) + (local_19 + 1);
                            local_17 = local_77 != 1;
                            local_8 = local_20;
                            local_15 = local_22;
                            local_16 = local_20;
                        }
                        local_9 = local_77;
                        local_5 = local_22;
                    } while (local_17);
                    local_7 = *(uint64_t *)(local_15 + 48) + (local_13 + 1);
                    local_11 = local_12 != 1;
                    local_8 = local_16;
                    local_10 = local_15;
                    local_4 = local_16;
                }
                local_1 = local_12;
                local_5 = local_15;
            } while (local_11);
            local_2 = *(uint32_t *)(local_10 + 64);
            local_3 += local_7 + 1;
            local_78 = local_4 != 1 && local_4 != local_2;
            local_5 = local_10;
            local_1 = local_4 - 1;
        } while (local_78);
    }
    return local_3 + 1;
}
