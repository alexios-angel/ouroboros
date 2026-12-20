uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

uint64_t mul128(uint64_t param_1, uint64_t param_2)
{
    return param_2 * param_1;
}

uint64_t muldiv(uint64_t param_1, uint64_t param_2, uint64_t param_3)
{
    return compiler_rt.udivmod.__udivti3(param_2 * param_1, (uint64_t)(((unsigned __int128)param_2 * (unsigned __int128)param_1) >> 64), param_3, 0);
}

uint64_t add128(uint64_t param_1, uint64_t param_2, uint64_t param_3)
{
    return param_3 + param_1;
}

void average(uint64_t param_1, uint64_t param_2)
{
    return;
}

void scale(uint64_t param_1)
{
    return;
}

uint32_t rotl(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1 = -param_2 & 0x1f;
    return (param_1 >> local_1) | (param_1 << (32 - local_1));
}

uint8_t popcount(uint64_t param_1)
{
    return POPCOUNT((uint8_t)param_1) + POPCOUNT((uint8_t)(param_1 >> 8)) + POPCOUNT((uint8_t)(param_1 >> 16)) + POPCOUNT((uint8_t)(param_1 >> 24)) + POPCOUNT((uint8_t)(param_1 >> 32)) + POPCOUNT((uint8_t)(param_1 >> 40)) + POPCOUNT((uint8_t)(param_1 >> 48)) + POPCOUNT((uint8_t)(param_1 >> 56));
}

uint64_t hash(uint64_t param_1)
{
    uint8_t local_1 = *(uint8_t *)param_1;
    uint64_t local_2;
    if ((uint32_t)local_1 == 0) {
        local_2 = 0x811c9dc5;
    } else {
        uint32_t local_3 = 0x811c9dc5;
        uint64_t local_4 = param_1 + 1;
        uint32_t local_5 = (uint32_t)local_1;
        uint64_t local_8;
        while (1) {
            uint64_t local_6 = local_4 + 1;
            uint32_t local_7 = (local_3 ^ local_5) * 0x1000193;
            local_8 = (uint64_t)local_7;
            uint32_t local_9 = (uint32_t)*(uint8_t *)local_4;
            if (local_9 == 0) break;
            local_3 = local_7;
            local_4 = local_6;
            local_5 = local_9;
        }
        local_2 = local_8;
    }
    return local_2;
}

uint32_t main(int32_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4, uint64_t param_5, uint64_t param_6, uint64_t param_7, uint64_t param_8)
{
    uint64_t local_1 = *(uint64_t *)param_2;
    uint8_t local_2 = *(uint8_t *)local_1;
    uint64_t local_3;
    if ((uint32_t)local_2 == 0) {
        local_3 = 0x811c9dc5;
    } else {
        uint32_t local_4 = 0x811c9dc5;
        uint32_t local_5 = (uint32_t)local_2;
        uint64_t local_6 = local_1 + 1;
        uint64_t local_9;
        while (1) {
            uint64_t local_7 = local_6 + 1;
            uint32_t local_8 = (local_4 ^ local_5) * 0x1000193;
            local_9 = (uint64_t)local_8;
            uint32_t local_10 = (uint32_t)*(uint8_t *)local_6;
            if (local_10 == 0) break;
            local_4 = local_8;
            local_5 = local_10;
            local_6 = local_7;
        }
        local_3 = local_9;
    }
    uint64_t local_11 = (int64_t)param_1 + 0xffff;
    uint64_t local_12 = (int64_t)param_1 * 0x3b9aca07;
    uint64_t local_13 = local_11 * 0x123456789abcdef;
    uint64_t local_14 = local_12 + (uint64_t)(((unsigned __int128)(int64_t)param_1 * 0x3b9aca07) >> 64);
    uint64_t local_15 = !INT_CARRY(local_12, (uint64_t)(((unsigned __int128)(int64_t)param_1 * 0x3b9aca07) >> 64)) ? local_14 : local_14 + 1;
    uint32_t local_16 = -param_1 & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((unsigned __int128)local_11 * 0x123456789abcdef) >> 64), ((uint64_t)(((unsigned __int128)local_15 * 0xaaaaaaaaaaaaaaab) >> 64) >> 1) + local_15 * 0x5555555555555555 + (int64_t)param_1 * 0x55555555693398ad, (uint64_t)((0xdeadbeef >> local_16) | (0xdeadbeef << (32 - local_16))), (uint64_t)(POPCOUNT(((uint8_t)param_1 - 1) * 239) + POPCOUNT((uint8_t)(local_13 >> 8)) + POPCOUNT((uint8_t)(local_13 >> 16)) + POPCOUNT((uint8_t)(local_13 >> 24)) + POPCOUNT((uint8_t)(local_13 >> 32)) + POPCOUNT((uint8_t)(local_13 >> 40)) + POPCOUNT((uint8_t)(local_13 >> 48)) + POPCOUNT((uint8_t)(local_13 >> 56))), local_3, param_7, param_8);
    return param_1 - 1;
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
    uint64_t local_1 = ~param_4;
    uint64_t local_34;
    uint64_t local_35;
    uint32_t local_66;
    uint64_t local_108;
    if (INT_CARRY(param_2, local_1) || INT_CARRY(param_2 + local_1, (uint64_t)(param_3 <= param_1))) {
        if (param_4 == 0) {
            uint32_t local_33;
            uint64_t local_36;
            if (param_3 <= param_2) {
                uint64_t local_2 = param_3 == 0 ? 0 : param_2 / param_3;
                uint64_t local_3 = LZCOUNT(param_3);
                uint64_t local_4 = local_3 & 0x3f;
                uint8_t local_5 = local_3 != 0;
                uint64_t local_6 = local_5 ? param_3 << local_4 : param_3;
                uint64_t local_7 = param_2 - local_2 * param_3;
                uint64_t local_8 = local_6 >> 32;
                uint64_t local_9 = local_5 ? (local_7 << local_4) | (param_1 >> ((uint64_t)-(uint32_t)local_3 & 0x3f)) : local_7;
                uint8_t local_10 = local_8 == 0;
                uint64_t local_11 = local_10 ? 0 : local_9 / local_8;
                uint64_t local_12 = local_5 ? param_1 << local_4 : param_1;
                uint64_t local_13 = local_12 >> 32;
                uint64_t local_14 = local_11;
                uint64_t local_15 = local_9 - local_11 * local_8;
                uint64_t local_16;
                uint32_t local_20;
                uint64_t local_21;
                do {
                    switch (local_14 >> 32 == 0 && (local_13 | (local_15 << 32)) >= local_14 * (uint64_t)(uint32_t)local_6) {
                    case 0:
                        {
                            uint64_t local_18 = local_15 + local_8;
                            uint64_t local_19 = local_14 - 1;
                            local_20 = local_18 >> 32 == 0;
                            local_21 = local_19;
                            local_15 = local_18;
                            local_16 = local_19;
                            break;
                        }
                    default:
                        local_16 = local_14;
                        local_20 = 0;
                    }
                    local_14 = local_21;
                } while (local_20);
                uint64_t local_22 = (local_13 | (local_9 << 32)) - local_16 * local_6;
                uint64_t local_23 = local_10 ? 0 : local_22 / local_8;
                uint64_t local_24 = local_23;
                uint64_t local_25 = local_22 - local_23 * local_8;
                uint64_t local_26;
                uint32_t local_30;
                uint64_t local_31;
                do {
                    switch (local_24 >> 32 == 0 && ((uint64_t)(uint32_t)local_12 | (local_25 << 32)) >= local_24 * (uint64_t)(uint32_t)local_6) {
                    case 0:
                        {
                            uint64_t local_28 = local_25 + local_8;
                            uint64_t local_29 = local_24 - 1;
                            local_30 = local_28 >> 32 == 0;
                            local_31 = local_29;
                            local_25 = local_28;
                            local_26 = local_29;
                            break;
                        }
                    default:
                        local_26 = local_24;
                        local_30 = 0;
                    }
                    local_24 = local_31;
                } while (local_30);
                uint64_t local_32 = local_26 + (local_16 << 32);
                local_33 = param_5 != 0;
                local_34 = local_32;
                local_35 = local_32;
                local_36 = (((uint64_t)(uint32_t)local_12 | (local_22 << 32)) - local_26 * local_6) >> local_4;
            } else {
                uint64_t local_37 = LZCOUNT(param_3);
                uint64_t local_38 = local_37 & 0x3f;
                uint8_t local_39 = local_37 != 0;
                uint64_t local_40 = local_39 ? param_3 << local_38 : param_3;
                uint64_t local_41 = local_40 >> 32;
                uint64_t local_42 = local_39 ? param_1 << local_38 : param_1;
                uint64_t local_43 = local_39 ? (param_1 >> ((uint64_t)-(uint32_t)local_37 & 0x3f)) | (param_2 << local_38) : param_2;
                uint64_t local_44 = local_42 >> 32;
                uint8_t local_45 = local_41 == 0;
                uint64_t local_46 = local_45 ? 0 : local_43 / local_41;
                uint64_t local_47 = local_46;
                uint64_t local_48 = local_43 - local_46 * local_41;
                uint64_t local_49;
                uint32_t local_53;
                uint64_t local_54;
                do {
                    switch (local_47 >> 32 == 0 && (local_44 | (local_48 << 32)) >= local_47 * (uint64_t)(uint32_t)local_40) {
                    case 0:
                        {
                            uint64_t local_51 = local_48 + local_41;
                            uint64_t local_52 = local_47 - 1;
                            local_53 = local_51 >> 32 == 0;
                            local_54 = local_52;
                            local_48 = local_51;
                            local_49 = local_52;
                            break;
                        }
                    default:
                        local_49 = local_47;
                        local_53 = 0;
                    }
                    local_47 = local_54;
                } while (local_53);
                uint64_t local_55 = (local_44 | (local_43 << 32)) - local_49 * local_40;
                uint64_t local_56 = local_45 ? 0 : local_55 / local_41;
                uint64_t local_57 = local_56;
                uint64_t local_58 = local_55 - local_56 * local_41;
                uint64_t local_59;
                uint32_t local_63;
                uint64_t local_64;
                do {
                    switch (local_57 >> 32 == 0 && ((uint64_t)(uint32_t)local_42 | (local_58 << 32)) >= local_57 * (uint64_t)(uint32_t)local_40) {
                    case 0:
                        {
                            uint64_t local_61 = local_58 + local_41;
                            uint64_t local_62 = local_57 - 1;
                            local_63 = local_61 >> 32 == 0;
                            local_64 = local_62;
                            local_58 = local_61;
                            local_59 = local_62;
                            break;
                        }
                    default:
                        local_59 = local_57;
                        local_63 = 0;
                    }
                    local_57 = local_64;
                } while (local_63);
                uint64_t local_65 = local_59 + (local_49 << 32);
                local_33 = param_5 != 0;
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
            uint64_t local_67 = LZCOUNT(param_4);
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
                uint64_t local_68 = local_67 & 0x3f;
                uint64_t local_69 = (uint64_t)-(uint32_t)local_67 & 0x3f;
                uint64_t local_70 = param_2 >> local_69;
                uint64_t local_71 = (param_3 >> local_69) | (param_4 << local_68);
                uint64_t local_72 = (param_1 >> local_69) | (param_2 << local_68);
                uint64_t local_73 = LZCOUNT(local_71);
                uint64_t local_74 = local_73 & 0x3f;
                uint64_t local_75;
                uint64_t local_76;
                uint64_t local_77;
                if (local_74 == 0) {
                    local_75 = local_71;
                    local_76 = local_70;
                    local_77 = local_72;
                } else {
                    local_75 = local_71 << local_74;
                    local_76 = (local_70 << local_74) | (local_72 >> ((uint64_t)-(uint32_t)local_73 & 0x3f));
                    local_77 = local_72 << local_74;
                }
                uint64_t local_78 = local_75 >> 32;
                uint64_t local_79 = local_77 >> 32;
                uint8_t local_80 = local_78 == 0;
                uint64_t local_81 = local_80 ? 0 : local_76 / local_78;
                uint64_t local_82 = local_81;
                uint64_t local_83 = local_76 - local_81 * local_78;
                uint64_t local_84;
                uint32_t local_88;
                uint64_t local_89;
                do {
                    switch (local_82 >> 32 == 0 && (local_79 | (local_83 << 32)) >= local_82 * (uint64_t)(uint32_t)local_75) {
                    case 0:
                        {
                            uint64_t local_86 = local_83 + local_78;
                            uint64_t local_87 = local_82 - 1;
                            local_88 = local_86 >> 32 == 0;
                            local_89 = local_87;
                            local_83 = local_86;
                            local_84 = local_87;
                            break;
                        }
                    default:
                        local_84 = local_82;
                        local_88 = 0;
                    }
                    local_82 = local_89;
                } while (local_88);
                uint64_t local_90 = (local_79 | (local_76 << 32)) - local_84 * local_75;
                uint64_t local_91 = local_80 ? 0 : local_90 / local_78;
                uint64_t local_92 = local_91;
                uint64_t local_93 = local_90 - local_91 * local_78;
                uint64_t local_94;
                uint32_t local_98;
                uint64_t local_99;
                do {
                    switch (local_92 >> 32 == 0 && ((uint64_t)(uint32_t)local_77 | (local_93 << 32)) >= local_92 * (uint64_t)(uint32_t)local_75) {
                    case 0:
                        {
                            uint64_t local_96 = local_93 + local_78;
                            uint64_t local_97 = local_92 - 1;
                            local_98 = local_96 >> 32 == 0;
                            local_99 = local_97;
                            local_93 = local_96;
                            local_94 = local_97;
                            break;
                        }
                    default:
                        local_94 = local_92;
                        local_98 = 0;
                    }
                    local_92 = local_99;
                } while (local_98);
                uint64_t local_100 = local_94 + (local_84 << 32);
                uint64_t local_101 = param_4 * local_100;
                uint64_t local_102 = local_101 + (uint64_t)(((unsigned __int128)param_3 * (unsigned __int128)local_100) >> 64);
                uint64_t local_103 = param_3 * local_100;
                uint8_t local_104;
                uint8_t local_105;
                if ((uint64_t)(((unsigned __int128)param_4 * (unsigned __int128)local_100) >> 64) != (uint64_t)INT_CARRY(local_101, (uint64_t)(((unsigned __int128)param_3 * (unsigned __int128)local_100) >> 64)) * 0xffffffffffffffff) {
                    local_104 = 0;
                    local_105 = 1;
                } else {
                    local_104 = local_102 == param_2;
                    local_105 = param_2 <= local_102;
                }
                uint32_t local_106;
                if (local_105 && !local_104) {
                    local_106 = 0;
                } else {
                    local_106 = local_102 != param_2 || local_103 <= param_1;
                }
                uint64_t local_107;
                uint64_t local_109;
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
    uint64_t local_110;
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
    return compiler_rt.udivmod.udivmod__func_187(param_1, param_2, param_3, param_4, 0);
}

void FUN_01010ca0(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010ca4(void)
{
    return (*(code *)DAT_01020e38)();
}
