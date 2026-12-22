uint64_t _init(void)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = DAT_00103fe8;
    if (local_1 == 0) {
        local_2 = local_1;
    } else {
        local_3 = __gmon_start__();
        local_2 = local_3;
    }
    return local_2;
}

uint64_t FUN_00101020(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_00103fc0)();
    return local_1;
}

uint64_t FUN_00101030(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101040(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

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
        local_32 = ((uint32_t *)CSWTCH_6)[local_18];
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

void entry(void)
{
    uint8_t stack_8[2147483640];
    uint64_t local_1;
    uint64_t local_2;
    uint64_t in_RAX;
    uint64_t stack_0;

    local_1 = (uint64_t)stack_8 & 0xfffffffffffffff0;
    local_2 = local_1 - 8;
    *(uint64_t *)local_2 = in_RAX;
    *(uint64_t *)(local_1 - 16) = local_2;
    __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, 0, 0);
}

uint64_t deregister_tm_clones(void)
{
    return (uint64_t)&completed_0;
}

uint64_t register_tm_clones(void)
{
    return 0;
}

uint64_t __do_global_dtors_aux(void)
{
    uint64_t local_1;
    uint64_t in_RAX;
    uint64_t local_2;

    if (completed_0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        local_2 = deregister_tm_clones();
        completed_0 = 1;
        local_1 = local_2;
    }
    return local_1;
}

uint64_t frame_dummy(void)
{
    uint64_t local_1;

    local_1 = register_tm_clones();
    return local_1;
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
    uint32_t local_8;
    uint64_t local_9;
    uint64_t local_10;
    uint8_t frame_b8[136];
    uint32_t local_11;
    uint32_t local_12;
    uint64_t local_13;
    uint64_t local_14;
    uint64_t local_15;
    uint64_t local_16;
    uint64_t local_17;
    uint64_t local_18;
    uint64_t local_19;
    uint32_t local_20;
    uint32_t local_21;
    uint32_t local_22;
    uint32_t local_23;
    uint32_t local_24;
    uint64_t local_25;
    uint64_t local_26;
    uint64_t local_27;
    uint32_t local_28;
    uint64_t local_29;
    uint64_t local_30;
    uint64_t local_31;
    uint64_t local_32;
    uint32_t local_33;
    uint64_t local_34;
    uint32_t local_35;
    uint32_t local_36;
    uint32_t local_37;
    uint64_t local_38;
    uint32_t local_39;
    uint32_t local_40;
    uint64_t local_41;
    uint64_t local_42;
    uint32_t local_43;
    uint64_t local_44;
    uint32_t local_45;
    uint64_t local_46;
    uint64_t local_47;
    uint32_t local_48;
    uint32_t local_49;
    uint32_t local_50;
    uint32_t local_51;
    uint32_t local_52;
    uint64_t local_53;
    uint64_t local_54;
    uint64_t local_55;
    uint64_t local_56;
    uint64_t local_57;
    uint32_t local_58;
    uint32_t local_59;
    uint32_t local_60;
    uint64_t local_61;
    uint64_t local_62;
    uint64_t local_63;
    uint32_t local_64;
    uint32_t local_65;
    uint32_t local_66;
    uint32_t local_67;
    uint64_t local_68;
    uint64_t local_69;
    uint64_t local_70;
    uint64_t local_71;
    uint64_t local_72;
    uint64_t local_73;
    uint64_t local_74;
    uint64_t local_75;
    uint64_t local_76;
    uint64_t local_77;
    uint64_t local_78;
    uint64_t local_79;
    uint64_t local_80;
    uint32_t local_81;
    uint32_t local_82;
    uint32_t local_83;
    uint32_t local_84;
    uint32_t local_85;
    uint32_t local_86;
    uint32_t local_87;
    uint64_t local_88;
    uint64_t local_89;
    uint64_t local_90;
    uint64_t local_91;
    uint64_t local_92;
    uint64_t local_93;
    uint32_t local_94;
    uint64_t local_95;
    uint64_t local_96;
    uint64_t local_97;
    uint64_t local_98;
    uint64_t local_99;
    uint64_t local_100;
    uint64_t local_101;
    uint64_t local_102;
    uint64_t local_103;
    uint32_t local_104;
    uint64_t local_105;
    uint64_t local_106;
    uint32_t local_107;
    uint32_t local_108;
    uint32_t local_109;
    uint64_t local_110;
    uint32_t local_111;
    uint64_t local_112;
    uint64_t local_113;
    uint32_t local_114;
    uint64_t local_115;
    uint32_t local_116;
    uint32_t local_117;
    uint32_t local_118;
    uint32_t local_119;
    uint64_t local_120;
    uint32_t local_121;
    uint64_t local_122;
    uint32_t local_123;
    uint32_t local_124;
    uint32_t local_125;
    uint32_t local_126;
    uint32_t local_127;
    uint32_t local_128;
    uint64_t local_129;
    uint32_t local_130;
    uint64_t local_131;
    uint32_t local_132;
    uint32_t local_133;
    uint32_t local_134;
    uint32_t local_135;
    uint64_t local_136;
    uint64_t local_137;
    uint32_t local_138;
    uint64_t local_139;
    uint64_t local_140;
    uint32_t local_141;
    uint32_t local_142;
    uint32_t local_143;
    uint64_t local_144;
    uint32_t local_145;
    uint64_t local_146;
    uint32_t local_147;
    uint64_t local_148;
    uint32_t local_149;
    uint32_t local_150;
    uint32_t local_151;
    uint64_t local_152;
    uint32_t local_153;
    uint64_t local_154;
    uint64_t local_155;
    uint64_t local_156;
    uint64_t local_157;
    uint64_t local_158;
    uint64_t local_159;
    uint32_t local_160;
    uint64_t local_161;
    uint64_t local_162;
    uint64_t local_163;
    uint32_t local_164;
    uint64_t local_165;
    uint64_t local_166;
    uint64_t local_167;
    uint64_t local_168;
    uint64_t local_169;
    uint32_t local_170;
    uint64_t local_171;
    uint64_t local_172;
    uint64_t local_173;
    uint64_t local_174;
    uint32_t local_175;
    uint64_t local_176;
    uint64_t local_177;
    uint32_t local_178;
    uint64_t local_179;
    uint64_t local_180;
    uint64_t local_181;
    uint32_t local_182;
    uint32_t local_183;
    uint64_t local_184;
    uint64_t local_185;
    uint32_t local_186;
    uint32_t local_187;
    uint64_t local_188;
    uint32_t local_189;
    uint64_t local_190;
    uint64_t local_191;
    uint32_t local_192;
    uint64_t local_193;
    uint32_t local_194;
    uint64_t local_195;
    uint32_t local_196;

    local_1 = n - 1;
    if (n <= 1) {
        local_2 = (uint64_t)n;
    } else {
        local_3 = n - (local_1 & 0xfffffffe);
        if (n == local_3) {
            local_4 = 0;
        } else {
            local_5 = n;
            local_6 = local_3;
            local_7 = (uint64_t)frame_b8;
            local_8 = local_1;
            local_9 = 0;
            do {
                local_11 = local_5 - 2;
                *(uint32_t *)(local_7 + 64) = local_6;
                *(uint32_t *)(local_7 + 84) = local_8 - (local_11 & 0xfffffffe);
                local_12 = local_8;
                local_13 = local_7;
                local_14 = 0;
                local_15 = local_9;
                local_16 = (uint64_t)local_11;
                do {
                    local_21 = local_12 - 1;
                    if (*(uint32_t *)(local_13 + 84) == local_12) {
                        local_17 = local_13;
                        local_18 = local_14;
                        local_19 = local_15;
                        local_20 = (uint32_t)local_16;
                        local_22 = 0;
                    } else {
                        local_23 = local_12 - 2;
                        *(uint64_t *)(local_13 + 48) = local_14;
                        *(uint32_t *)(local_13 + 88) = local_21 - (local_23 & 0xfffffffe);
                        local_24 = local_21;
                        local_25 = local_13;
                        local_26 = 0;
                        local_27 = local_16;
                        local_28 = local_23;
                        local_29 = local_15;
                        do {
                            local_35 = local_24 - 1;
                            if (*(uint32_t *)(local_25 + 88) == local_24) {
                                local_30 = local_25;
                                local_31 = local_26;
                                local_32 = local_27;
                                local_33 = local_28;
                                local_34 = local_29;
                                local_36 = 0;
                            } else {
                                local_37 = local_24 - 2;
                                *(uint64_t *)(local_25 + 56) = local_26;
                                *(uint32_t *)(local_25 + 68) = local_37;
                                *(uint32_t *)(local_25 + 92) = local_35 - (local_37 & 0xfffffffe);
                                local_38 = local_25;
                                local_39 = local_28;
                                local_40 = local_35;
                                local_41 = 0;
                                local_42 = local_29;
                                local_43 = (uint32_t)local_27;
                                do {
                                    local_49 = local_40 - 1;
                                    if (*(uint32_t *)(local_38 + 92) == local_40) {
                                        local_44 = local_38;
                                        local_45 = local_39;
                                        local_46 = local_41;
                                        local_47 = local_42;
                                        local_48 = local_43;
                                        local_50 = 0;
                                    } else {
                                        local_51 = local_40 - 2;
                                        *(uint64_t *)(local_38 + 72) = local_41;
                                        *(uint32_t *)(local_38 + 80) = local_51;
                                        local_52 = local_39;
                                        local_53 = (uint64_t)local_43;
                                        local_54 = local_38;
                                        local_55 = local_49 - (local_51 & 0xfffffffe);
                                        local_56 = local_42;
                                        local_57 = 0;
                                        local_58 = local_49;
                                        do {
                                            local_64 = local_58 - 1;
                                            if (local_58 == (uint32_t)local_55) {
                                                local_59 = local_52;
                                                local_60 = (uint32_t)local_53;
                                                local_61 = local_54;
                                                local_62 = local_56;
                                                local_63 = local_57;
                                                local_65 = 0;
                                            } else {
                                                local_66 = local_58 - 2;
                                                local_67 = local_64;
                                                local_68 = local_53;
                                                local_69 = local_54;
                                                local_70 = local_55;
                                                local_71 = local_56;
                                                local_72 = local_64 - (local_66 & 0xfffffffe);
                                                local_73 = 0;
                                                local_74 = (uint64_t)local_52;
                                                local_75 = (uint64_t)local_66;
                                                do {
                                                    local_83 = local_67 - 1;
                                                    if (local_67 == (uint32_t)local_72) {
                                                        local_76 = local_68;
                                                        local_77 = local_69;
                                                        local_78 = local_70;
                                                        local_79 = local_71;
                                                        local_80 = local_73;
                                                        local_81 = (uint32_t)local_74;
                                                        local_82 = (uint32_t)local_75;
                                                        local_84 = 0;
                                                    } else {
                                                        local_85 = local_67 - 2;
                                                        *(uint32_t *)(local_69 + 16) = local_67 - 4;
                                                        *(uint32_t *)(local_69 + 40) = local_83 - (local_85 & 0xfffffffe);
                                                        local_86 = local_67 - 3;
                                                        local_87 = local_83;
                                                        local_88 = local_68;
                                                        local_89 = local_69;
                                                        local_90 = local_70;
                                                        local_91 = local_71;
                                                        local_92 = 0;
                                                        local_93 = local_72;
                                                        local_94 = local_67 - 5;
                                                        local_95 = (uint64_t)local_85;
                                                        local_96 = local_74;
                                                        local_97 = local_75;
                                                        do {
                                                            if (local_87 == *(uint32_t *)(local_89 + 40)) {
                                                                local_98 = local_88;
                                                                local_99 = local_89;
                                                                local_100 = local_90;
                                                                local_101 = local_91;
                                                                local_102 = local_92;
                                                                local_103 = local_93;
                                                                local_104 = (uint32_t)local_95;
                                                                local_105 = local_96;
                                                                local_106 = local_97;
                                                                local_107 = 0;
                                                            } else {
                                                                *(uint32_t *)(local_89 + 32) = local_87;
                                                                *(uint64_t *)(local_89 + 24) = local_91;
                                                                local_108 = *(uint32_t *)(local_89 + 16);
                                                                *(uint32_t *)(local_89 + 36) = (uint32_t)local_96;
                                                                *(uint32_t *)(local_89 + 20) = local_87 - 4 - (local_86 & 0xfffffffe);
                                                                *(uint64_t *)(local_89 + 8) = 0;
                                                                *(uint32_t *)(local_89 + 44) = local_87 - 6 - (local_108 & 0xfffffffe);
                                                                if (*(uint32_t *)(local_89 + 20) == local_94) {
                                                                    local_109 = (uint32_t)local_88;
                                                                    local_110 = local_89;
                                                                    local_111 = (uint32_t)local_97;
                                                                    local_112 = local_92;
                                                                    local_113 = local_93;
                                                                    local_114 = local_94;
                                                                    local_115 = local_95;
                                                                    local_116 = 0;
                                                                } else {
                                                                    local_117 = (uint32_t)local_88;
                                                                    local_118 = local_94;
                                                                    local_119 = local_94 + 2;
                                                                    local_120 = local_89;
                                                                    local_121 = (uint32_t)local_97;
                                                                    local_122 = local_92;
                                                                    local_123 = (uint32_t)local_93;
                                                                    local_124 = local_94;
                                                                    local_125 = (uint32_t)local_95;
                                                                    while (1) {
                                                                        local_126 = local_117;
                                                                        local_127 = local_118;
                                                                        local_128 = local_119;
                                                                        local_129 = 0;
                                                                        local_130 = local_121;
                                                                        local_131 = local_122;
                                                                        local_132 = local_123;
                                                                        local_133 = local_124;
                                                                        local_134 = local_125;
                                                                        while (1) {
                                                                            *(uint32_t *)(local_120 + 124) = local_134;
                                                                            local_135 = local_128 - 2;
                                                                            *(uint32_t *)(local_120 + 120) = local_126;
                                                                            *(uint32_t *)(local_120 + 116) = local_130;
                                                                            *(uint32_t *)(local_120 + 112) = local_127;
                                                                            *(uint32_t *)(local_120 + 108) = local_133;
                                                                            *(uint32_t *)(local_120 + 104) = local_132;
                                                                            *(uint64_t *)(local_120 + 96) = local_131;
                                                                            local_136 = fib(local_128 - 1);
                                                                            local_137 = *(uint64_t *)(local_120 + 96);
                                                                            local_138 = *(uint32_t *)(local_120 + 104);
                                                                            local_139 = (uint64_t)local_138;
                                                                            local_140 = local_129 + local_136;
                                                                            local_141 = *(uint32_t *)(local_120 + 108);
                                                                            local_142 = *(uint32_t *)(local_120 + 112);
                                                                            local_143 = *(uint32_t *)(local_120 + 116);
                                                                            local_144 = (uint64_t)local_143;
                                                                            local_145 = *(uint32_t *)(local_120 + 120);
                                                                            local_146 = (uint64_t)local_145;
                                                                            local_147 = *(uint32_t *)(local_120 + 124);
                                                                            local_148 = (uint64_t)local_147;
                                                                            if (local_128 == 3 || sborrow32(local_135, 1) != ((int32_t)(local_128 - 3) < 0)) break;
                                                                            local_126 = local_145;
                                                                            local_127 = local_142;
                                                                            local_128 = local_135;
                                                                            local_129 = local_140;
                                                                            local_130 = local_143;
                                                                            local_131 = local_137;
                                                                            local_132 = local_138;
                                                                            local_133 = local_141;
                                                                            local_134 = local_147;
                                                                        }
                                                                        *(uint64_t *)(local_120 + 8) = *(uint64_t *)(local_120 + 8) + ((uint64_t)(local_142 & 0x1) + local_140);
                                                                        local_149 = local_142 - 2;
                                                                        if (*(uint32_t *)(local_120 + 44) == local_149) {
                                                                            local_150 = 2;
                                                                            local_151 = 0;
                                                                        } else {
                                                                            if (*(uint32_t *)(local_120 + 20) != local_149) {
                                                                                local_150 = 0;
                                                                                local_151 = 1;
                                                                            } else {
                                                                                local_150 = 1;
                                                                                local_151 = 0;
                                                                            }
                                                                        }
                                                                        if (!local_151) break;
                                                                        local_117 = local_145;
                                                                        local_118 = local_149;
                                                                        local_119 = local_142;
                                                                        local_121 = local_143;
                                                                        local_122 = local_137;
                                                                        local_123 = local_138;
                                                                        local_124 = local_141;
                                                                        local_125 = local_147;
                                                                    }
                                                                    switch (local_150) {
                                                                    case 1:
                                                                        local_116 = 0;
                                                                        break;
                                                                    default:
                                                                        local_152 = (uint64_t)(int32_t)(local_142 + 1) + *(uint64_t *)(local_120 + 8);
                                                                        local_153 = *(uint32_t *)(local_120 + 32);
                                                                        local_154 = *(uint64_t *)(local_120 + 24);
                                                                        local_155 = (uint64_t)*(uint32_t *)(local_120 + 36);
                                                                        local_116 = 1;
                                                                    }
                                                                    local_109 = local_145;
                                                                    local_110 = local_120;
                                                                    local_111 = local_143;
                                                                    local_112 = local_137;
                                                                    local_113 = local_139;
                                                                    local_114 = local_141;
                                                                    local_115 = local_148;
                                                                    local_156 = local_146;
                                                                    local_157 = local_120;
                                                                    local_158 = local_137;
                                                                    local_159 = local_139;
                                                                    local_160 = local_141;
                                                                    local_161 = local_148;
                                                                    local_162 = local_144;
                                                                }
                                                                switch (local_116) {
                                                                case 0:
                                                                    local_163 = *(uint64_t *)(local_110 + 8) + 1;
                                                                    local_164 = *(uint32_t *)(local_110 + 32);
                                                                    local_165 = (uint64_t)local_109;
                                                                    local_166 = local_110;
                                                                    local_167 = *(uint64_t *)(local_110 + 24);
                                                                    local_168 = local_112;
                                                                    local_169 = local_113;
                                                                    local_170 = local_114;
                                                                    local_171 = local_115;
                                                                    local_172 = (uint64_t)*(uint32_t *)(local_110 + 36);
                                                                    local_173 = (uint64_t)local_111;
                                                                    break;
                                                                default:
                                                                    local_163 = local_152;
                                                                    local_164 = local_153;
                                                                    local_165 = local_156;
                                                                    local_166 = local_157;
                                                                    local_167 = local_154;
                                                                    local_168 = local_158;
                                                                    local_169 = local_159;
                                                                    local_170 = local_160;
                                                                    local_171 = local_161;
                                                                    local_172 = local_155;
                                                                    local_173 = local_162;
                                                                }
                                                                *(uint32_t *)(local_166 + 16) = *(uint32_t *)(local_166 + 16) - 2;
                                                                local_174 = local_168 + local_163;
                                                                if (local_164 != 3) {
                                                                    local_107 = 1;
                                                                } else {
                                                                    local_107 = 0;
                                                                }
                                                                local_86 -= 2;
                                                                local_175 = local_164 - 2;
                                                                local_88 = local_165;
                                                                local_176 = local_166;
                                                                local_91 = local_167;
                                                                local_92 = local_174;
                                                                local_93 = local_169;
                                                                local_94 = local_170 - 2;
                                                                local_95 = local_171;
                                                                local_96 = local_172;
                                                                local_97 = local_173;
                                                                local_98 = local_165;
                                                                local_99 = local_166;
                                                                local_100 = (uint64_t)(uint32_t)local_90;
                                                                local_90 = (uint64_t)(uint32_t)local_90;
                                                                local_101 = local_167;
                                                                local_102 = local_174;
                                                                local_103 = local_169;
                                                                local_104 = (uint32_t)local_171;
                                                                local_105 = local_172;
                                                                local_106 = local_173;
                                                            }
                                                            local_87 = local_175;
                                                            local_89 = local_176;
                                                        } while (local_107);
                                                        local_177 = local_73 + (local_102 + 1);
                                                        if (local_104 != 1) {
                                                            local_84 = 1;
                                                        } else {
                                                            local_84 = 0;
                                                        }
                                                        local_178 = local_104;
                                                        local_68 = local_98;
                                                        local_69 = local_99;
                                                        local_70 = local_100;
                                                        local_71 = local_101;
                                                        local_179 = local_103;
                                                        local_73 = local_177;
                                                        local_74 = local_105;
                                                        local_75 = local_106;
                                                        local_76 = local_98;
                                                        local_77 = local_99;
                                                        local_78 = local_100;
                                                        local_79 = local_101;
                                                        local_80 = local_177;
                                                        local_81 = (uint32_t)local_105;
                                                        local_82 = (uint32_t)local_106;
                                                    }
                                                    local_67 = local_178;
                                                    local_72 = local_179;
                                                } while (local_84);
                                                local_180 = local_57 + (local_80 + 1);
                                                if (local_82 != 1) {
                                                    local_65 = 1;
                                                } else {
                                                    local_65 = 0;
                                                }
                                                local_52 = local_81;
                                                local_53 = local_76;
                                                local_54 = local_77;
                                                local_181 = local_78;
                                                local_56 = local_79;
                                                local_57 = local_180;
                                                local_182 = local_82;
                                                local_59 = local_81;
                                                local_60 = (uint32_t)local_76;
                                                local_61 = local_77;
                                                local_62 = local_79;
                                                local_63 = local_180;
                                            }
                                            local_55 = local_181;
                                            local_58 = local_182;
                                        } while (local_65);
                                        local_183 = *(uint32_t *)(local_61 + 80);
                                        local_184 = *(uint64_t *)(local_61 + 72) + (local_63 + 1);
                                        if (local_183 != 1) {
                                            local_50 = 1;
                                        } else {
                                            local_50 = 0;
                                        }
                                        local_185 = local_61;
                                        local_39 = local_59;
                                        local_186 = local_183;
                                        local_41 = local_184;
                                        local_42 = local_62;
                                        local_43 = local_60;
                                        local_44 = local_61;
                                        local_45 = local_59;
                                        local_46 = local_184;
                                        local_47 = local_62;
                                        local_48 = local_60;
                                    }
                                    local_38 = local_185;
                                    local_40 = local_186;
                                } while (local_50);
                                local_187 = *(uint32_t *)(local_44 + 68);
                                local_188 = *(uint64_t *)(local_44 + 56) + (local_46 + 1);
                                if (local_187 != 1) {
                                    local_36 = 1;
                                } else {
                                    local_36 = 0;
                                }
                                local_189 = local_187;
                                local_190 = local_44;
                                local_26 = local_188;
                                local_27 = (uint64_t)local_48;
                                local_28 = local_45;
                                local_29 = local_47;
                                local_30 = local_44;
                                local_31 = local_188;
                                local_32 = (uint64_t)local_48;
                                local_33 = local_45;
                                local_34 = local_47;
                            }
                            local_24 = local_189;
                            local_25 = local_190;
                        } while (local_36);
                        local_191 = *(uint64_t *)(local_30 + 48) + (local_31 + 1);
                        if (local_33 != 1) {
                            local_22 = 1;
                        } else {
                            local_22 = 0;
                        }
                        local_192 = local_33;
                        local_193 = local_30;
                        local_14 = local_191;
                        local_15 = local_34;
                        local_16 = local_32;
                        local_17 = local_30;
                        local_18 = local_191;
                        local_19 = local_34;
                        local_20 = (uint32_t)local_32;
                    }
                    local_12 = local_192;
                    local_13 = local_193;
                } while (local_22);
                local_194 = *(uint32_t *)(local_17 + 64);
                local_195 = local_19 + (local_18 + 1);
                if (local_20 == 1) {
                    local_196 = 0;
                } else {
                    if (local_20 != local_194) {
                        local_196 = 1;
                    } else {
                        local_196 = 0;
                    }
                }
                local_5 = local_20;
                local_6 = local_194;
                local_7 = local_17;
                local_8 = local_20 - 1;
                local_9 = local_195;
                local_10 = local_195;
            } while (local_196);
            local_4 = local_10;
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
        local_1 = (uint64_t)((uint32_t *)CSWTCH_6)[c];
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

void _fini(void)
{
    return;
}
