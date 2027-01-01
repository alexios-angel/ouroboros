/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern int __printf_chk(int flag, const char *format, ...);
uint64_t fib(int32_t param_1);

uint32_t CSWTCH_6[8] = {10, 21, 32, 43, 54, 65, 0xffffffff, 87};

int main(int argc, char **argv)
{
    uint64_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    int32_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint64_t local_8;
    uint32_t local_9;
    uint32_t local_10;
    uint64_t local_11;
    uint32_t local_12;
    uint64_t local_13;
    uint32_t local_14;
    uint64_t local_15;
    uint32_t local_16;
    uint32_t local_17;
    uint64_t local_18;
    uint32_t local_19;
    uint64_t local_20;
    uint64_t local_21;
    uint32_t local_22;
    uint64_t local_23;
    uint64_t local_24;
    uint32_t local_25;
    uint64_t local_26;
    uint32_t local_27;
    uint64_t local_28;
    uint32_t local_29;
    uint32_t local_30;
    uint32_t local_31;
    uint32_t local_32;
    uint32_t local_33;
    uint32_t local_34;
    uint32_t local_35;
    uint64_t local_36;
    uint32_t local_37;
    uint32_t local_38;
    uint64_t local_39;
    uint32_t local_40;

    if (1 < argc) {
        local_1 = strtol((char *)*(uint64_t *)((uint64_t)argv + 8), 0, 10);
        if ((uint32_t)local_1 != 0) {
            local_2 = 0;
        } else {
            local_2 = 1;
        }
        local_3 = (uint64_t)(int32_t)((uint32_t)local_1 + 1);
        local_4 = (uint32_t)local_1;
    } else {
        local_3 = 11;
        local_4 = 10;
        local_2 = 0;
    }
    switch (local_2) {
    case 0:
        local_5 = local_3;
        local_6 = 0;
        while (1) {
            if (((uint8_t)local_5 & 0x1) != 0) {
                local_7 = local_5 * 3;
                local_8 = local_7 + 1;
                local_9 = local_6 + 1;
                if (local_7 == 0) {
                    local_10 = 0;
                } else {
                    local_10 = 1;
                }
                local_11 = local_8;
                local_12 = local_9;
                local_13 = local_8;
                local_14 = local_9;
            } else {
                local_15 = local_5 >> 1;
                local_16 = local_6 + 1;
                if (local_15 != 1) {
                    local_10 = 1;
                } else {
                    local_10 = 0;
                }
                local_11 = local_15;
                local_12 = local_16;
                local_13 = local_15;
                local_14 = local_16;
            }
            if (!local_10) break;
            local_5 = local_11;
            local_6 = local_12;
        }
        if (local_4 <= 0) {
            if ((uint32_t)(uint64_t)((int64_t)(((uint64_t)(uint32_t)((uint64_t)local_4 >> 32) << 32) | ((uint64_t)(uint32_t)local_4)) % 8) <= 7) {
                local_17 = 0;
            } else {
                local_17 = 1;
            }
            local_18 = 0;
            local_19 = 0;
        } else {
            if (((uint8_t)local_4 & 0x1) == 0) {
                local_20 = local_13;
                local_21 = 0;
                local_22 = 0;
            } else {
                if (local_4 == 1) {
                    local_22 = 1;
                } else {
                    local_22 = 0;
                }
                local_20 = 2;
                local_21 = 1;
            }
            switch (local_22) {
            case 0:
                local_23 = local_20;
                local_24 = local_21;
                while (1) {
                    local_25 = local_24 + 1 + local_23 * 2;
                    local_26 = (uint64_t)local_25;
                    local_27 = (uint32_t)local_23 + 2;
                    local_28 = (uint64_t)local_27;
                    if (local_27 == local_4 + 1) break;
                    local_23 = local_28;
                    local_24 = local_26;
                }
                local_19 = local_25;
                break;
            default:
                local_19 = 1;
            }
            local_18 = local_4 & 0x7;
            local_17 = 0;
        }
        local_29 = local_14;
        local_30 = local_4;
        local_31 = local_14;
        break;
    default:
        local_18 = 0;
        local_29 = 0;
        local_19 = 0;
        local_30 = 0;
        local_17 = 0;
    }
    switch (local_17) {
    case 0:
        local_32 = CSWTCH_6[local_18];
        local_33 = local_29;
        local_34 = local_19;
        local_35 = local_30;
        break;
    default:
        local_32 = 0xffffffff;
        local_33 = local_31;
        local_34 = 0;
        local_35 = local_4;
    }
    local_36 = fib(local_35);
    local_37 = local_35 * 12;
    local_38 = 18;
    while (1) {
        local_39 = (uint64_t)local_38;
        local_40 = local_37 % local_38;
        if (local_40 == 0) break;
        local_37 = local_38;
        local_38 = local_40;
    }
    __printf_chk(2, "gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", local_39, local_36, (uint64_t)local_32, (uint64_t)local_34, local_33);
    return 0;
}

/* Greatest common divisor, by Euclid's remainders. */
uint32_t gcd(uint32_t a, uint32_t b)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;

    if (b == 0) {
        local_1 = a;
    } else {
        local_2 = a;
        local_3 = b;
        do {
            local_4 = local_2 % local_3;
            local_2 = local_3;
            local_3 = local_4;
        } while (local_4 != 0);
        local_1 = local_2;
    }
    return local_1;
}

/* The n-th Fibonacci number, by plain recursion. */
uint64_t fib(int32_t n)
{
    uint32_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint64_t local_8;
    uint32_t local_9;
    uint32_t local_10;
    uint64_t local_11;
    uint64_t local_12;
    uint64_t local_13;
    uint32_t local_14;
    uint32_t local_15;
    uint32_t local_16;
    uint32_t local_17;
    uint32_t local_18;
    uint64_t local_19;
    uint64_t local_20;
    uint32_t local_21;
    uint64_t local_22;
    uint64_t local_23;
    uint32_t local_24;
    uint32_t local_25;
    uint32_t local_26;
    uint32_t local_27;
    uint32_t local_28;
    uint32_t local_29;
    uint64_t local_30;
    uint32_t local_31;
    uint32_t local_32;
    uint64_t local_33;
    uint32_t local_34;
    uint32_t local_35;
    uint32_t local_36;
    uint32_t local_37;
    uint32_t local_38;
    uint64_t local_39;
    uint64_t local_40;
    uint64_t local_41;
    uint32_t local_42;
    uint32_t local_43;
    uint32_t local_44;
    uint64_t local_45;
    uint32_t local_46;
    uint32_t local_47;
    uint32_t local_48;
    uint32_t local_49;
    uint64_t local_50;
    uint64_t local_51;
    uint64_t local_52;
    uint64_t local_53;
    uint64_t local_54;
    uint64_t local_55;
    uint64_t local_56;
    uint64_t local_57;
    uint64_t local_58;
    uint32_t local_59;
    uint32_t local_60;
    uint32_t local_61;
    uint32_t local_62;
    uint32_t local_63;
    uint32_t local_64;
    uint32_t local_65;
    uint64_t local_66;
    uint64_t local_67;
    uint64_t local_68;
    uint64_t local_69;
    uint32_t local_70;
    uint64_t local_71;
    uint64_t local_72;
    uint64_t local_73;
    uint32_t local_74;
    uint64_t local_75;
    uint64_t local_76;
    uint64_t local_77;
    uint64_t local_78;
    uint32_t local_79;
    uint64_t local_80;
    uint64_t local_81;
    uint32_t local_82;
    uint32_t local_83;
    uint64_t local_84;
    uint64_t local_85;
    uint64_t local_86;
    uint32_t local_87;
    uint32_t local_88;
    uint32_t local_89;
    uint64_t local_90;
    uint32_t local_91;
    uint64_t local_92;
    int32_t local_93;
    uint64_t local_94;
    uint64_t local_95;
    uint64_t local_96;
    uint64_t local_97;
    uint64_t local_98;
    uint64_t local_99;
    uint64_t local_100;
    uint32_t local_101;
    uint32_t local_102;
    uint32_t local_103;
    uint64_t local_104;
    uint64_t local_105;
    uint64_t local_106;
    uint64_t local_107;
    uint64_t local_108;
    uint64_t local_109;
    uint64_t local_110;
    uint64_t local_111;
    uint64_t local_112;
    uint64_t local_113;
    uint64_t local_114;
    uint64_t local_115;
    uint64_t local_116;
    uint32_t local_117;
    uint64_t local_118;
    uint32_t local_119;
    uint64_t local_120;
    uint64_t local_121;
    uint64_t local_122;
    uint32_t local_123;
    uint64_t local_124;
    uint32_t local_125;
    uint64_t local_126;
    uint32_t local_127;
    uint64_t local_128;
    uint32_t local_129;
    uint64_t local_130;
    uint32_t local_131;

    local_1 = n - 1;
    if (n <= 1) {
        local_2 = (uint64_t)n;
    } else {
        local_3 = n - (local_1 & 0xfffffffe);
        if (n == local_3) {
            local_4 = 0;
        } else {
            local_5 = n;
            local_6 = local_1;
            local_7 = 0;
            do {
                local_9 = local_5 - 2;
                local_10 = local_6;
                local_11 = 0;
                local_12 = (uint64_t)local_9;
                do {
                    local_15 = local_10 - 1;
                    if (local_6 - (local_9 & 0xfffffffe) == local_10) {
                        local_13 = local_11;
                        local_14 = (uint32_t)local_12;
                        local_16 = 0;
                    } else {
                        local_17 = local_10 - 2;
                        local_18 = local_15;
                        local_19 = 0;
                        local_20 = local_12;
                        local_21 = local_17;
                        do {
                            local_25 = local_18 - 1;
                            if (local_15 - (local_17 & 0xfffffffe) == local_18) {
                                local_22 = local_19;
                                local_23 = local_20;
                                local_24 = local_21;
                                local_26 = 0;
                            } else {
                                local_27 = local_18 - 2;
                                local_28 = local_21;
                                local_29 = local_25;
                                local_30 = 0;
                                local_31 = (uint32_t)local_20;
                                do {
                                    local_35 = local_29 - 1;
                                    if (local_25 - (local_27 & 0xfffffffe) == local_29) {
                                        local_32 = local_28;
                                        local_33 = local_30;
                                        local_34 = local_31;
                                        local_36 = 0;
                                    } else {
                                        local_37 = local_29 - 2;
                                        local_38 = local_28;
                                        local_39 = (uint64_t)local_31;
                                        local_40 = local_35 - (local_37 & 0xfffffffe);
                                        local_41 = 0;
                                        local_42 = local_35;
                                        do {
                                            local_46 = local_42 - 1;
                                            if (local_42 == (uint32_t)local_40) {
                                                local_43 = local_38;
                                                local_44 = (uint32_t)local_39;
                                                local_45 = local_41;
                                                local_47 = 0;
                                            } else {
                                                local_48 = local_42 - 2;
                                                local_49 = local_46;
                                                local_50 = local_39;
                                                local_51 = local_40;
                                                local_52 = local_46 - (local_48 & 0xfffffffe);
                                                local_53 = 0;
                                                local_54 = (uint64_t)local_38;
                                                local_55 = (uint64_t)local_48;
                                                do {
                                                    local_61 = local_49 - 1;
                                                    if (local_49 == (uint32_t)local_52) {
                                                        local_56 = local_50;
                                                        local_57 = local_51;
                                                        local_58 = local_53;
                                                        local_59 = (uint32_t)local_54;
                                                        local_60 = (uint32_t)local_55;
                                                        local_62 = 0;
                                                    } else {
                                                        local_63 = local_49 - 2;
                                                        local_64 = local_49 - 3;
                                                        local_65 = local_61;
                                                        local_66 = local_50;
                                                        local_67 = local_51;
                                                        local_68 = 0;
                                                        local_69 = local_52;
                                                        local_70 = local_49 - 5;
                                                        local_71 = (uint64_t)local_63;
                                                        local_72 = local_54;
                                                        local_73 = local_55;
                                                        local_74 = local_49 - 4;
                                                        do {
                                                            if (local_65 == local_61 - (local_63 & 0xfffffffe)) {
                                                                local_75 = local_66;
                                                                local_76 = local_67;
                                                                local_77 = local_68;
                                                                local_78 = local_69;
                                                                local_79 = (uint32_t)local_71;
                                                                local_80 = local_72;
                                                                local_81 = local_73;
                                                                local_82 = 0;
                                                            } else {
                                                                local_83 = local_65 - 4 - (local_64 & 0xfffffffe);
                                                                if (local_83 == local_70) {
                                                                    local_84 = local_69;
                                                                    local_85 = local_71;
                                                                    local_86 = 0;
                                                                    local_87 = 0;
                                                                } else {
                                                                    local_88 = local_70;
                                                                    local_89 = local_70 + 2;
                                                                    local_90 = 0;
                                                                    while (1) {
                                                                        local_91 = local_89;
                                                                        local_92 = 0;
                                                                        while (1) {
                                                                            local_93 = local_91 - 2;
                                                                            local_94 = fib(local_91 - 1);
                                                                            local_95 = (uint64_t)(uint32_t)local_69;
                                                                            local_96 = local_92 + local_94;
                                                                            local_97 = (uint64_t)(uint32_t)local_73;
                                                                            local_98 = (uint64_t)(uint32_t)local_66;
                                                                            local_99 = (uint64_t)(uint32_t)local_71;
                                                                            if (1 >= local_93) break;
                                                                            local_91 = local_93;
                                                                            local_92 = local_96;
                                                                        }
                                                                        local_100 = local_90 + ((uint64_t)(local_88 & 0x1) + local_96);
                                                                        local_101 = local_88 - 2;
                                                                        if (local_65 - 6 - (local_74 & 0xfffffffe) == local_101) {
                                                                            local_102 = 2;
                                                                            local_103 = 0;
                                                                        } else {
                                                                            if (local_83 != local_101) {
                                                                                local_102 = 0;
                                                                                local_103 = 1;
                                                                            } else {
                                                                                local_102 = 1;
                                                                                local_103 = 0;
                                                                            }
                                                                        }
                                                                        if (!local_103) break;
                                                                        local_89 = local_88;
                                                                        local_88 = local_101;
                                                                        local_90 = local_100;
                                                                    }
                                                                    switch (local_102) {
                                                                    case 1:
                                                                        local_87 = 0;
                                                                        break;
                                                                    default:
                                                                        local_104 = (uint64_t)(int32_t)(local_88 + 1) + local_100;
                                                                        local_105 = (uint64_t)(uint32_t)local_72;
                                                                        local_87 = 1;
                                                                    }
                                                                    local_84 = local_95;
                                                                    local_85 = local_99;
                                                                    local_86 = local_100;
                                                                    local_106 = local_98;
                                                                    local_107 = local_95;
                                                                    local_108 = local_99;
                                                                    local_109 = local_97;
                                                                }
                                                                switch (local_87) {
                                                                case 0:
                                                                    local_110 = local_86 + 1;
                                                                    local_111 = (uint64_t)(uint32_t)local_66;
                                                                    local_112 = local_84;
                                                                    local_113 = local_85;
                                                                    local_114 = (uint64_t)(uint32_t)local_72;
                                                                    local_115 = (uint64_t)(uint32_t)local_73;
                                                                    break;
                                                                default:
                                                                    local_110 = local_104;
                                                                    local_111 = local_106;
                                                                    local_112 = local_107;
                                                                    local_113 = local_108;
                                                                    local_114 = local_105;
                                                                    local_115 = local_109;
                                                                }
                                                                local_116 = local_68 + local_110;
                                                                if (local_65 != 3) {
                                                                    local_82 = 1;
                                                                } else {
                                                                    local_82 = 0;
                                                                }
                                                                local_64 -= 2;
                                                                local_117 = local_65 - 2;
                                                                local_66 = local_111;
                                                                local_68 = local_116;
                                                                local_69 = local_112;
                                                                local_70 -= 2;
                                                                local_71 = local_113;
                                                                local_72 = local_114;
                                                                local_73 = local_115;
                                                                local_74 -= 2;
                                                                local_75 = local_111;
                                                                local_76 = (uint64_t)(uint32_t)local_67;
                                                                local_67 = (uint64_t)(uint32_t)local_67;
                                                                local_77 = local_116;
                                                                local_78 = local_112;
                                                                local_79 = (uint32_t)local_113;
                                                                local_80 = local_114;
                                                                local_81 = local_115;
                                                            }
                                                            local_65 = local_117;
                                                        } while (local_82);
                                                        local_118 = local_53 + (local_77 + 1);
                                                        if (local_79 != 1) {
                                                            local_62 = 1;
                                                        } else {
                                                            local_62 = 0;
                                                        }
                                                        local_119 = local_79;
                                                        local_50 = local_75;
                                                        local_51 = local_76;
                                                        local_120 = local_78;
                                                        local_53 = local_118;
                                                        local_54 = local_80;
                                                        local_55 = local_81;
                                                        local_56 = local_75;
                                                        local_57 = local_76;
                                                        local_58 = local_118;
                                                        local_59 = (uint32_t)local_80;
                                                        local_60 = (uint32_t)local_81;
                                                    }
                                                    local_49 = local_119;
                                                    local_52 = local_120;
                                                } while (local_62);
                                                local_121 = local_41 + (local_58 + 1);
                                                if (local_60 != 1) {
                                                    local_47 = 1;
                                                } else {
                                                    local_47 = 0;
                                                }
                                                local_38 = local_59;
                                                local_39 = local_56;
                                                local_122 = local_57;
                                                local_41 = local_121;
                                                local_123 = local_60;
                                                local_43 = local_59;
                                                local_44 = (uint32_t)local_56;
                                                local_45 = local_121;
                                            }
                                            local_40 = local_122;
                                            local_42 = local_123;
                                        } while (local_47);
                                        local_124 = local_30 + (local_45 + 1);
                                        if (local_29 != 3) {
                                            local_36 = 1;
                                        } else {
                                            local_36 = 0;
                                        }
                                        local_28 = local_43;
                                        local_125 = local_37;
                                        local_30 = local_124;
                                        local_31 = local_44;
                                        local_32 = local_43;
                                        local_33 = local_124;
                                        local_34 = local_44;
                                    }
                                    local_29 = local_125;
                                } while (local_36);
                                local_126 = local_19 + (local_33 + 1);
                                if (local_18 != 3) {
                                    local_26 = 1;
                                } else {
                                    local_26 = 0;
                                }
                                local_127 = local_27;
                                local_19 = local_126;
                                local_20 = (uint64_t)local_34;
                                local_21 = local_32;
                                local_22 = local_126;
                                local_23 = (uint64_t)local_34;
                                local_24 = local_32;
                            }
                            local_18 = local_127;
                        } while (local_26);
                        local_128 = local_11 + (local_22 + 1);
                        if (local_24 != 1) {
                            local_16 = 1;
                        } else {
                            local_16 = 0;
                        }
                        local_129 = local_24;
                        local_11 = local_128;
                        local_12 = local_23;
                        local_13 = local_128;
                        local_14 = (uint32_t)local_23;
                    }
                    local_10 = local_129;
                } while (local_16);
                local_130 = local_7 + (local_13 + 1);
                if (local_14 == 1) {
                    local_131 = 0;
                } else {
                    if (local_14 != local_3) {
                        local_131 = 1;
                    } else {
                        local_131 = 0;
                    }
                }
                local_5 = local_14;
                local_6 = local_14 - 1;
                local_7 = local_130;
                local_8 = local_130;
            } while (local_131);
            local_4 = local_8;
        }
        local_2 = local_4 + 1;
    }
    return local_2;
}

/* Sorts a small code into one of a few classes through a switch. */
uint64_t classify(uint32_t c)
{
    uint64_t local_1;

    if (7 < c) {
        local_1 = 0xffffffff;
    } else {
        local_1 = (uint64_t)CSWTCH_6[c];
    }
    return local_1;
}

/* The sum of 1 to n. */
uint32_t sum_to(int32_t n)
{
    uint32_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint32_t local_4;
    uint64_t local_5;
    uint64_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint32_t local_9;
    uint64_t local_10;

    if (n <= 0) {
        local_1 = 0;
    } else {
        if ((n & 0x1) == 0) {
            local_2 = 1;
            local_3 = 0;
            local_4 = 0;
        } else {
            if (n == 1) {
                local_4 = 1;
            } else {
                local_4 = 0;
            }
            local_2 = 2;
            local_3 = 1;
        }
        switch (local_4) {
        case 0:
            local_5 = local_2;
            local_6 = local_3;
            while (1) {
                local_7 = local_6 + 1 + local_5 * 2;
                local_8 = (uint64_t)local_7;
                local_9 = (uint32_t)local_5 + 2;
                local_10 = (uint64_t)local_9;
                if (local_9 == n + 1) break;
                local_5 = local_10;
                local_6 = local_8;
            }
            local_1 = local_7;
            break;
        default:
            local_1 = 1;
        }
    }
    return local_1;
}

/* Counts the Collatz steps from n down to 1. */
uint64_t collatz(uint64_t n)
{
    uint32_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint64_t local_8;
    uint32_t local_9;
    uint64_t local_10;

    if (n != 1) {
        local_1 = 0;
        local_2 = n;
        do {
            if (((uint8_t)local_2 & 0x1) != 0) {
                local_4 = local_2 * 3;
                local_5 = local_1 + 1;
                if (local_4 == 0) {
                    local_6 = 0;
                } else {
                    local_6 = 1;
                }
                local_1 = local_5;
                local_7 = local_4 + 1;
                local_3 = (uint64_t)local_5;
            } else {
                local_8 = local_2 >> 1;
                local_9 = local_1 + 1;
                if (local_8 != 1) {
                    local_6 = 1;
                } else {
                    local_6 = 0;
                }
                local_1 = local_9;
                local_7 = local_8;
                local_3 = (uint64_t)local_9;
            }
            local_2 = local_7;
        } while (local_6);
        local_10 = local_3;
    } else {
        local_10 = 0;
    }
    return local_10;
}
