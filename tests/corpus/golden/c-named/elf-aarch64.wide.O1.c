uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

/* 64 by 64 bit multiply with a 128-bit result. */
unsigned __int128 mul128(uint64_t a, uint64_t b)
{
    return (unsigned __int128)b * (unsigned __int128)a;
}

/* a times b over divisor, with a 128-bit product in between. */
uint64_t muldiv(uint64_t a, uint64_t b, uint64_t divisor)
{
    return (unsigned __int128)b * (unsigned __int128)a / (unsigned __int128)divisor;
}

/* Adds two 128-bit integers passed as halves. */
unsigned __int128 add128(uint64_t a_low, uint64_t a_high, uint64_t b_low, uint64_t b_high)
{
    return ((unsigned __int128)b_high << 64 | b_low) + ((unsigned __int128)a_high << 64 | a_low);
}

double average(uint64_t values, uint32_t count)
{
    uint32_t local_1;
    double local_2;
    double local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint64_t local_6;
    double local_7;
    uint64_t local_8;
    uint64_t local_9;
    double local_10;
    uint32_t local_11;
    double local_12;
    uint64_t local_13;
    double local_14;
    uint64_t local_15;
    uint64_t local_16;
    double local_17;
    uint64_t local_18;
    uint64_t local_19;
    double local_20;
    double local_21;

    if ((int32_t)count < 1) {
        if (count != 0) {
            local_1 = 0;
        } else {
            local_1 = 1;
        }
        local_2 = 0.0;
        local_3 = 0.0;
    } else {
        if (4 <= count) {
            local_4 = (uint64_t)count & 0x7ffffffc;
            local_5 = values + 16;
            local_6 = local_4;
            local_7 = 0.0;
            while (1) {
                local_8 = local_6 - 4;
                local_9 = local_5 + 32;
                local_10 = local_7 + *(double *)(local_5 - 16) + *(double *)(local_5 - 8) + *(double *)local_5 + *(double *)(local_5 + 8);
                if (local_6 == 4) break;
                local_5 = local_9;
                local_6 = local_8;
                local_7 = local_10;
            }
            if (local_4 == (uint64_t)count) {
                local_11 = 0;
            } else {
                local_11 = 1;
            }
            local_12 = local_10;
            local_13 = local_4;
            local_14 = local_10;
        } else {
            local_13 = 0;
            local_14 = 0.0;
            local_11 = 1;
        }
        switch (local_11) {
        case 0:
            local_2 = local_12;
            break;
        default:
            local_15 = (uint64_t)count - local_13;
            local_16 = values + (local_13 << 3);
            local_17 = local_14;
            while (1) {
                local_18 = local_16 + 8;
                local_19 = local_15 - 1;
                local_20 = local_17 + *(double *)local_16;
                if (local_15 == 1) break;
                local_15 = local_19;
                local_16 = local_18;
                local_17 = local_20;
            }
            local_2 = local_20;
        }
        local_1 = 0;
    }
    switch (local_1) {
    case 0:
        local_21 = local_2 / (double)(int32_t)count;
        break;
    default:
        local_21 = local_3;
    }
    return local_21;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

/* Rotates a 32-bit value left. */
uint32_t rotl(uint32_t value, uint32_t shift)
{
    uint32_t local_1;

    local_1 = -shift & 0x1f;
    return (value >> local_1) | (value << (32 - local_1));
}

/* Counts set bits by clearing the lowest one each turn. */
uint8_t popcount(uint64_t bits)
{
    return (uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)(POPCOUNT((uint8_t)bits) + POPCOUNT((uint8_t)(bits >> 8))) + POPCOUNT((uint8_t)(bits >> 16))) + POPCOUNT((uint8_t)(bits >> 24))) + POPCOUNT((uint8_t)(bits >> 32))) + POPCOUNT((uint8_t)(bits >> 40))) + POPCOUNT((uint8_t)(bits >> 48))) + POPCOUNT((uint8_t)(bits >> 56));
}

/* FNV-1a hash of a string, 32 bits. */
uint64_t hash(uint64_t text)
{
    uint8_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint32_t local_9;

    local_1 = *(uint8_t *)text;
    if ((uint32_t)local_1 == 0) {
        local_2 = 0x811c9dc5;
    } else {
        local_3 = 0x811c9dc5;
        local_4 = text + 1;
        local_5 = (uint32_t)local_1;
        while (1) {
            local_6 = local_4 + 1;
            local_7 = (local_3 ^ local_5) * 0x1000193;
            local_8 = (uint64_t)local_7;
            local_9 = (uint32_t)*(uint8_t *)local_4;
            if (local_9 == 0) break;
            local_3 = local_7;
            local_4 = local_6;
            local_5 = local_9;
        }
        local_2 = local_8;
    }
    return local_2;
}

int main(int argc, char **argv)
{
    uint64_t local_1;
    uint8_t local_2;
    uint64_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint64_t local_9;
    uint32_t local_10;
    uint64_t local_11;
    uint64_t local_12;
    uint64_t local_13;
    uint64_t local_14;
    uint64_t local_15;
    uint32_t local_16;

    local_1 = *(uint64_t *)argv;
    local_2 = *(uint8_t *)local_1;
    if ((uint32_t)local_2 == 0) {
        local_3 = 0x811c9dc5;
    } else {
        local_4 = 0x811c9dc5;
        local_5 = (uint32_t)local_2;
        local_6 = local_1 + 1;
        while (1) {
            local_7 = local_6 + 1;
            local_8 = (local_4 ^ local_5) * 0x1000193;
            local_9 = (uint64_t)local_8;
            local_10 = (uint32_t)*(uint8_t *)local_6;
            if (local_10 == 0) break;
            local_4 = local_8;
            local_5 = local_10;
            local_6 = local_7;
        }
        local_3 = local_9;
    }
    local_11 = (uint64_t)argc + 0xffff;
    local_12 = (uint64_t)argc * 0x3b9aca07;
    local_13 = local_11 * 0x123456789abcdef;
    local_14 = local_12 + (uint64_t)(((unsigned __int128)(uint64_t)argc * 0x3b9aca07) >> 64);
    if (!INT_CARRY(local_12, (uint64_t)(((unsigned __int128)(uint64_t)argc * 0x3b9aca07) >> 64))) {
        local_15 = local_14;
    } else {
        local_15 = local_14 + 1;
    }
    local_16 = -argc & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((unsigned __int128)local_11 * 0x123456789abcdef) >> 64), ((uint64_t)(((unsigned __int128)local_15 * 0xaaaaaaaaaaaaaaab) >> 64) >> 1) + local_15 * 0x5555555555555555 + (uint64_t)argc * 0x55555555693398ad, 3.0, (double)(0.5f + 1.25f * (float)argc), (uint64_t)((0xdeadbeef >> local_16) | (0xdeadbeef << (32 - local_16))), (uint64_t)(uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)((uint8_t)(POPCOUNT((uint8_t)((uint8_t)((uint8_t)argc - 1) * 239)) + POPCOUNT((uint8_t)(local_13 >> 8))) + POPCOUNT((uint8_t)(local_13 >> 16))) + POPCOUNT((uint8_t)(local_13 >> 24))) + POPCOUNT((uint8_t)(local_13 >> 32))) + POPCOUNT((uint8_t)(local_13 >> 40))) + POPCOUNT((uint8_t)(local_13 >> 48))) + POPCOUNT((uint8_t)(local_13 >> 56))), local_3);
    return argc - 1;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t compiler_rt.udivmod.udivmod__func_187(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4, uint64_t param_5)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    uint64_t local_8;
    uint64_t local_9;
    uint8_t local_10;
    uint64_t local_11;
    uint64_t local_12;
    uint64_t local_13;
    uint64_t local_14;
    uint64_t local_15;
    uint64_t local_16;
    uint32_t local_17;
    uint64_t local_18;
    uint64_t local_19;
    uint32_t local_20;
    uint64_t local_21;
    uint64_t local_22;
    uint64_t local_23;
    uint64_t local_24;
    uint64_t local_25;
    uint64_t local_26;
    uint32_t local_27;
    uint64_t local_28;
    uint64_t local_29;
    uint32_t local_30;
    uint64_t local_31;
    uint64_t local_32;
    uint32_t local_33;
    uint64_t local_34;
    uint64_t local_35;
    uint64_t local_36;
    uint64_t local_37;
    uint64_t local_38;
    uint8_t local_39;
    uint64_t local_40;
    uint64_t local_41;
    uint64_t local_42;
    uint64_t local_43;
    uint64_t local_44;
    uint8_t local_45;
    uint64_t local_46;
    uint64_t local_47;
    uint64_t local_48;
    uint64_t local_49;
    uint32_t local_50;
    uint64_t local_51;
    uint64_t local_52;
    uint32_t local_53;
    uint64_t local_54;
    uint64_t local_55;
    uint64_t local_56;
    uint64_t local_57;
    uint64_t local_58;
    uint64_t local_59;
    uint32_t local_60;
    uint64_t local_61;
    uint64_t local_62;
    uint32_t local_63;
    uint64_t local_64;
    uint64_t local_65;
    uint32_t local_66;
    uint64_t local_67;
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
    uint8_t local_80;
    uint64_t local_81;
    uint64_t local_82;
    uint64_t local_83;
    uint64_t local_84;
    uint32_t local_85;
    uint64_t local_86;
    uint64_t local_87;
    uint32_t local_88;
    uint64_t local_89;
    uint64_t local_90;
    uint64_t local_91;
    uint64_t local_92;
    uint64_t local_93;
    uint64_t local_94;
    uint32_t local_95;
    uint64_t local_96;
    uint64_t local_97;
    uint32_t local_98;
    uint64_t local_99;
    uint64_t local_100;
    uint64_t local_101;
    uint64_t local_102;
    uint64_t local_103;
    uint8_t local_104;
    uint8_t local_105;
    uint32_t local_106;
    uint64_t local_107;
    uint64_t local_108;
    uint64_t local_109;
    uint64_t local_110;

    local_1 = ~param_4;
    if (INT_CARRY(param_2, local_1) || INT_CARRY(param_2 + local_1, (uint64_t)(param_3 <= param_1))) {
        if (param_4 == 0) {
            if (param_3 <= param_2) {
                if (param_3 == 0) {
                    local_2 = 0;
                } else {
                    local_2 = param_2 / param_3;
                }
                local_3 = LZCOUNT(param_3);
                local_4 = local_3 & 0x3f;
                local_5 = local_3 != 0;
                if (local_5) {
                    local_6 = param_3 << local_4;
                } else {
                    local_6 = param_3;
                }
                local_7 = param_2 - local_2 * param_3;
                local_8 = local_6 >> 32;
                if (local_5) {
                    local_9 = (local_7 << local_4) | (param_1 >> ((uint64_t)-(uint32_t)local_3 & 0x3f));
                } else {
                    local_9 = local_7;
                }
                local_10 = local_8 == 0;
                if (local_10) {
                    local_11 = 0;
                } else {
                    local_11 = local_9 / local_8;
                }
                if (local_5) {
                    local_12 = param_1 << local_4;
                } else {
                    local_12 = param_1;
                }
                local_13 = local_12 >> 32;
                local_14 = local_11;
                local_15 = local_9 - local_11 * local_8;
                do {
                    if (local_14 >> 32 != 0) {
                        local_17 = 0;
                    } else {
                        if ((local_13 | (local_15 << 32)) < local_14 * (uint64_t)(uint32_t)local_6) {
                            local_17 = 0;
                        } else {
                            local_17 = 1;
                        }
                    }
                    switch (local_17) {
                    case 0:
                        local_18 = local_15 + local_8;
                        local_19 = local_14 - 1;
                        if (local_18 >> 32 != 0) {
                            local_20 = 0;
                        } else {
                            local_20 = 1;
                        }
                        local_21 = local_19;
                        local_15 = local_18;
                        local_16 = local_19;
                        break;
                    default:
                        local_16 = local_14;
                        local_20 = 0;
                    }
                    local_14 = local_21;
                } while (local_20);
                local_22 = (local_13 | (local_9 << 32)) - local_16 * local_6;
                if (local_10) {
                    local_23 = 0;
                } else {
                    local_23 = local_22 / local_8;
                }
                local_24 = local_23;
                local_25 = local_22 - local_23 * local_8;
                do {
                    if (local_24 >> 32 != 0) {
                        local_27 = 0;
                    } else {
                        if (((uint64_t)(uint32_t)local_12 | (local_25 << 32)) < local_24 * (uint64_t)(uint32_t)local_6) {
                            local_27 = 0;
                        } else {
                            local_27 = 1;
                        }
                    }
                    switch (local_27) {
                    case 0:
                        local_28 = local_25 + local_8;
                        local_29 = local_24 - 1;
                        if (local_28 >> 32 != 0) {
                            local_30 = 0;
                        } else {
                            local_30 = 1;
                        }
                        local_31 = local_29;
                        local_25 = local_28;
                        local_26 = local_29;
                        break;
                    default:
                        local_26 = local_24;
                        local_30 = 0;
                    }
                    local_24 = local_31;
                } while (local_30);
                local_32 = local_26 + (local_16 << 32);
                if (param_5 == 0) {
                    local_33 = 0;
                } else {
                    local_33 = 1;
                }
                local_34 = local_32;
                local_35 = local_32;
                local_36 = (((uint64_t)(uint32_t)local_12 | (local_22 << 32)) - local_26 * local_6) >> local_4;
            } else {
                local_37 = LZCOUNT(param_3);
                local_38 = local_37 & 0x3f;
                local_39 = local_37 != 0;
                if (local_39) {
                    local_40 = param_3 << local_38;
                } else {
                    local_40 = param_3;
                }
                local_41 = local_40 >> 32;
                if (local_39) {
                    local_42 = param_1 << local_38;
                } else {
                    local_42 = param_1;
                }
                if (local_39) {
                    local_43 = (param_1 >> ((uint64_t)-(uint32_t)local_37 & 0x3f)) | (param_2 << local_38);
                } else {
                    local_43 = param_2;
                }
                local_44 = local_42 >> 32;
                local_45 = local_41 == 0;
                if (local_45) {
                    local_46 = 0;
                } else {
                    local_46 = local_43 / local_41;
                }
                local_47 = local_46;
                local_48 = local_43 - local_46 * local_41;
                do {
                    if (local_47 >> 32 != 0) {
                        local_50 = 0;
                    } else {
                        if ((local_44 | (local_48 << 32)) < local_47 * (uint64_t)(uint32_t)local_40) {
                            local_50 = 0;
                        } else {
                            local_50 = 1;
                        }
                    }
                    switch (local_50) {
                    case 0:
                        local_51 = local_48 + local_41;
                        local_52 = local_47 - 1;
                        if (local_51 >> 32 != 0) {
                            local_53 = 0;
                        } else {
                            local_53 = 1;
                        }
                        local_54 = local_52;
                        local_48 = local_51;
                        local_49 = local_52;
                        break;
                    default:
                        local_49 = local_47;
                        local_53 = 0;
                    }
                    local_47 = local_54;
                } while (local_53);
                local_55 = (local_44 | (local_43 << 32)) - local_49 * local_40;
                if (local_45) {
                    local_56 = 0;
                } else {
                    local_56 = local_55 / local_41;
                }
                local_57 = local_56;
                local_58 = local_55 - local_56 * local_41;
                do {
                    if (local_57 >> 32 != 0) {
                        local_60 = 0;
                    } else {
                        if (((uint64_t)(uint32_t)local_42 | (local_58 << 32)) < local_57 * (uint64_t)(uint32_t)local_40) {
                            local_60 = 0;
                        } else {
                            local_60 = 1;
                        }
                    }
                    switch (local_60) {
                    case 0:
                        local_61 = local_58 + local_41;
                        local_62 = local_57 - 1;
                        if (local_61 >> 32 != 0) {
                            local_63 = 0;
                        } else {
                            local_63 = 1;
                        }
                        local_64 = local_62;
                        local_58 = local_61;
                        local_59 = local_62;
                        break;
                    default:
                        local_59 = local_57;
                        local_63 = 0;
                    }
                    local_57 = local_64;
                } while (local_63);
                local_65 = local_59 + (local_49 << 32);
                if (param_5 != 0) {
                    local_33 = 1;
                } else {
                    local_33 = 0;
                }
                local_34 = local_65;
                local_35 = local_65;
                local_36 = (((uint64_t)(uint32_t)local_42 | (local_55 << 32)) - local_59 * local_40) >> local_38;
            }
            switch (local_33) {
            case 0:
                local_66 = 0;
                break;
            default:
                *(uint64_t *)param_5 = local_36;
                *(uint64_t *)(param_5 + 8) = 0;
                local_66 = 1;
            }
        } else {
            local_67 = LZCOUNT(param_4);
            if (local_67 == 0) {
                if (param_5 == 0) {
                    local_35 = 1;
                } else {
                    *(uint64_t *)param_5 = param_1 - param_3;
                    *(uint64_t *)(param_5 + 8) = param_2 - (param_4 + (uint64_t)(param_1 < param_3));
                    local_35 = 1;
                }
                local_66 = 1;
            } else {
                local_68 = local_67 & 0x3f;
                local_69 = (uint64_t)-(uint32_t)local_67 & 0x3f;
                local_70 = param_2 >> local_69;
                local_71 = (param_3 >> local_69) | (param_4 << local_68);
                local_72 = (param_1 >> local_69) | (param_2 << local_68);
                local_73 = LZCOUNT(local_71);
                local_74 = local_73 & 0x3f;
                if (local_74 == 0) {
                    local_75 = local_71;
                    local_76 = local_70;
                    local_77 = local_72;
                } else {
                    local_75 = local_71 << local_74;
                    local_76 = (local_70 << local_74) | (local_72 >> ((uint64_t)-(uint32_t)local_73 & 0x3f));
                    local_77 = local_72 << local_74;
                }
                local_78 = local_75 >> 32;
                local_79 = local_77 >> 32;
                local_80 = local_78 == 0;
                if (local_80) {
                    local_81 = 0;
                } else {
                    local_81 = local_76 / local_78;
                }
                local_82 = local_81;
                local_83 = local_76 - local_81 * local_78;
                do {
                    if (local_82 >> 32 != 0) {
                        local_85 = 0;
                    } else {
                        if ((local_79 | (local_83 << 32)) < local_82 * (uint64_t)(uint32_t)local_75) {
                            local_85 = 0;
                        } else {
                            local_85 = 1;
                        }
                    }
                    switch (local_85) {
                    case 0:
                        local_86 = local_83 + local_78;
                        local_87 = local_82 - 1;
                        if (local_86 >> 32 != 0) {
                            local_88 = 0;
                        } else {
                            local_88 = 1;
                        }
                        local_89 = local_87;
                        local_83 = local_86;
                        local_84 = local_87;
                        break;
                    default:
                        local_84 = local_82;
                        local_88 = 0;
                    }
                    local_82 = local_89;
                } while (local_88);
                local_90 = (local_79 | (local_76 << 32)) - local_84 * local_75;
                if (local_80) {
                    local_91 = 0;
                } else {
                    local_91 = local_90 / local_78;
                }
                local_92 = local_91;
                local_93 = local_90 - local_91 * local_78;
                do {
                    if (local_92 >> 32 != 0) {
                        local_95 = 0;
                    } else {
                        if (((uint64_t)(uint32_t)local_77 | (local_93 << 32)) < local_92 * (uint64_t)(uint32_t)local_75) {
                            local_95 = 0;
                        } else {
                            local_95 = 1;
                        }
                    }
                    switch (local_95) {
                    case 0:
                        local_96 = local_93 + local_78;
                        local_97 = local_92 - 1;
                        if (local_96 >> 32 != 0) {
                            local_98 = 0;
                        } else {
                            local_98 = 1;
                        }
                        local_99 = local_97;
                        local_93 = local_96;
                        local_94 = local_97;
                        break;
                    default:
                        local_94 = local_92;
                        local_98 = 0;
                    }
                    local_92 = local_99;
                } while (local_98);
                local_100 = local_94 + (local_84 << 32);
                local_101 = param_4 * local_100;
                local_102 = local_101 + (uint64_t)(((unsigned __int128)param_3 * (unsigned __int128)local_100) >> 64);
                local_103 = param_3 * local_100;
                if ((uint64_t)(((unsigned __int128)param_4 * (unsigned __int128)local_100) >> 64) != (uint64_t)INT_CARRY(local_101, (uint64_t)(((unsigned __int128)param_3 * (unsigned __int128)local_100) >> 64)) * 0xffffffffffffffff) {
                    local_104 = 0;
                    local_105 = 1;
                } else {
                    local_104 = local_102 == param_2;
                    local_105 = param_2 <= local_102;
                }
                if (local_105 && !local_104) {
                    local_106 = 0;
                } else {
                    if (local_102 != param_2) {
                        local_106 = 1;
                    } else {
                        if (local_103 <= param_1) {
                            local_106 = 1;
                        } else {
                            local_106 = 0;
                        }
                    }
                }
                switch (local_106) {
                case 0:
                    local_107 = (uint64_t)(local_103 < param_3) * 0xffffffffffffffff - param_4 + local_102;
                    local_108 = local_100 - 1;
                    local_109 = local_103 - param_3;
                    break;
                default:
                    local_107 = local_102;
                    local_108 = local_100;
                    local_109 = local_103;
                }
                if (param_5 != 0) {
                    *(uint64_t *)param_5 = param_1 - local_109;
                    *(uint64_t *)(param_5 + 8) = param_2 - (local_107 + (uint64_t)(param_1 < local_109));
                }
                local_66 = 2;
            }
        }
    } else {
        if (param_5 == 0) {
            local_66 = 2;
        } else {
            *(uint64_t *)param_5 = param_1;
            *(uint64_t *)(param_5 + 8) = param_2;
            local_66 = 0;
        }
        local_34 = 0;
        local_108 = 0;
    }
    switch (local_66) {
    case 0:
        local_110 = local_34;
        break;
    case 1:
        local_110 = local_35;
        break;
    default:
        local_110 = local_108;
    }
    return local_110;
}

uint64_t compiler_rt.udivmod.__udivti3(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    uint64_t local_1;

    local_1 = compiler_rt.udivmod.udivmod__func_187(param_1, param_2, param_3, param_4, 0);
    return local_1;
}

void FUN_01010ca0(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010ca4(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_01020e38)();
    return local_1;
}
