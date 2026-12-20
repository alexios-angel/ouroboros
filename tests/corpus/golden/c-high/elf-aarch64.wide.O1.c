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
}

void scale(uint64_t param_1)
{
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
    if ((uint32_t)local_1 == 0) return 0x811c9dc5;
    uint32_t local_2 = 0x811c9dc5;
    uint64_t local_3 = param_1 + 1;
    uint32_t local_4 = (uint32_t)local_1;
    uint64_t local_6;
    while (1) {
        uint64_t local_5 = local_3 + 1;
        local_2 = (local_2 ^ local_4) * 0x1000193;
        local_6 = (uint64_t)local_2;
        local_4 = (uint32_t)*(uint8_t *)local_3;
        if (local_4 == 0) break;
        local_3 = local_5;
    }
    return local_6;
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
        while (1) {
            uint64_t local_7 = local_6 + 1;
            local_4 = (local_4 ^ local_5) * 0x1000193;
            local_3 = (uint64_t)local_4;
            local_5 = (uint32_t)*(uint8_t *)local_6;
            if (local_5 == 0) break;
            local_6 = local_7;
        }
    }
    uint64_t local_8 = (int64_t)param_1 + 0xffff;
    uint64_t local_9 = (int64_t)param_1 * 0x3b9aca07;
    uint64_t local_10 = local_8 * 0x123456789abcdef;
    uint64_t local_11 = local_9 + (uint64_t)(((unsigned __int128)(int64_t)param_1 * 0x3b9aca07) >> 64);
    uint64_t local_12 = !INT_CARRY(local_9, (uint64_t)(((unsigned __int128)(int64_t)param_1 * 0x3b9aca07) >> 64)) ? local_11 : local_11 + 1;
    uint32_t local_13 = -param_1 & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((unsigned __int128)local_8 * 0x123456789abcdef) >> 64), local_12 / 3 + local_12 * 0x5555555555555555 + (int64_t)param_1 * 0x55555555693398ad, (uint64_t)((0xdeadbeef >> local_13) | (0xdeadbeef << (32 - local_13))), (uint64_t)(POPCOUNT(((uint8_t)param_1 - 1) * 239) + POPCOUNT((uint8_t)(local_10 >> 8)) + POPCOUNT((uint8_t)(local_10 >> 16)) + POPCOUNT((uint8_t)(local_10 >> 24)) + POPCOUNT((uint8_t)(local_10 >> 32)) + POPCOUNT((uint8_t)(local_10 >> 40)) + POPCOUNT((uint8_t)(local_10 >> 48)) + POPCOUNT((uint8_t)(local_10 >> 56))), local_3, param_7, param_8);
    return param_1 - 1;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
}

struct s_983fff {
    uint64_t field_0;
    uint64_t field_8;
};

uint64_t compiler_rt.udivmod.udivmod__func_187(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4, struct s_983fff *param_5)
{
    uint64_t local_1 = ~param_4;
    uint64_t local_24;
    uint64_t local_26;
    uint32_t local_48;
    uint64_t local_71;
    if (INT_CARRY(param_2, local_1) || INT_CARRY(param_2 + local_1, (uint64_t)(param_3 <= param_1))) {
        if (param_4 == 0) {
            uint32_t local_25;
            uint64_t local_27;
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
                uint64_t local_14 = local_9 - local_11 * local_8;
                uint64_t local_15;
                uint32_t local_16;
                uint64_t local_17;
                do {
                    if (local_11 >> 32 == 0 && (local_13 | (local_14 << 32)) >= local_11 * (uint64_t)(uint32_t)local_6) {
                        local_15 = local_11;
                        local_16 = 0;
                    } else {
                        local_14 += local_8;
                        local_17 = local_11 - 1;
                        local_16 = local_14 >> 32 == 0;
                        local_15 = local_17;
                    }
                    local_11 = local_17;
                } while (local_16);
                uint64_t local_18 = (local_13 | (local_9 << 32)) - local_15 * local_6;
                uint64_t local_19 = local_10 ? 0 : local_18 / local_8;
                uint64_t local_20 = local_18 - local_19 * local_8;
                uint64_t local_21;
                uint32_t local_22;
                uint64_t local_23;
                do {
                    if (local_19 >> 32 == 0 && ((uint64_t)(uint32_t)local_12 | (local_20 << 32)) >= local_19 * (uint64_t)(uint32_t)local_6) {
                        local_21 = local_19;
                        local_22 = 0;
                    } else {
                        local_20 += local_8;
                        local_23 = local_19 - 1;
                        local_22 = local_20 >> 32 == 0;
                        local_21 = local_23;
                    }
                    local_19 = local_23;
                } while (local_22);
                local_24 = local_21 + (local_15 << 32);
                local_25 = param_5 != 0;
                local_26 = local_24;
                local_27 = (((uint64_t)(uint32_t)local_12 | (local_18 << 32)) - local_21 * local_6) >> local_4;
            } else {
                uint64_t local_28 = LZCOUNT(param_3);
                uint64_t local_29 = local_28 & 0x3f;
                uint8_t local_30 = local_28 != 0;
                uint64_t local_31 = local_30 ? param_3 << local_29 : param_3;
                uint64_t local_32 = local_31 >> 32;
                uint64_t local_33 = local_30 ? param_1 << local_29 : param_1;
                uint64_t local_34 = local_30 ? (param_1 >> ((uint64_t)-(uint32_t)local_28 & 0x3f)) | (param_2 << local_29) : param_2;
                uint64_t local_35 = local_33 >> 32;
                uint8_t local_36 = local_32 == 0;
                uint64_t local_37 = local_36 ? 0 : local_34 / local_32;
                uint64_t local_38 = local_34 - local_37 * local_32;
                uint64_t local_39;
                uint32_t local_40;
                uint64_t local_41;
                do {
                    if (local_37 >> 32 == 0 && (local_35 | (local_38 << 32)) >= local_37 * (uint64_t)(uint32_t)local_31) {
                        local_39 = local_37;
                        local_40 = 0;
                    } else {
                        local_38 += local_32;
                        local_41 = local_37 - 1;
                        local_40 = local_38 >> 32 == 0;
                        local_39 = local_41;
                    }
                    local_37 = local_41;
                } while (local_40);
                uint64_t local_42 = (local_35 | (local_34 << 32)) - local_39 * local_31;
                uint64_t local_43 = local_36 ? 0 : local_42 / local_32;
                uint64_t local_44 = local_42 - local_43 * local_32;
                uint64_t local_45;
                uint32_t local_46;
                uint64_t local_47;
                do {
                    if (local_43 >> 32 == 0 && ((uint64_t)(uint32_t)local_33 | (local_44 << 32)) >= local_43 * (uint64_t)(uint32_t)local_31) {
                        local_45 = local_43;
                        local_46 = 0;
                    } else {
                        local_44 += local_32;
                        local_47 = local_43 - 1;
                        local_46 = local_44 >> 32 == 0;
                        local_45 = local_47;
                    }
                    local_43 = local_47;
                } while (local_46);
                local_24 = local_45 + (local_39 << 32);
                local_25 = param_5 != 0;
                local_26 = local_24;
                local_27 = (((uint64_t)(uint32_t)local_33 | (local_42 << 32)) - local_45 * local_31) >> local_29;
            }
            if (local_25) {
                param_5->field_0 = local_27;
                param_5->field_8 = 0;
                local_48 = 1;
            } else {
                local_48 = 0;
            }
        } else {
            uint64_t local_49 = LZCOUNT(param_4);
            if (local_49 == 0) {
                if (param_5 == 0) {
                    local_26 = 1;
                } else {
                    param_5->field_0 = param_1 - param_3;
                    param_5->field_8 = param_2 - (param_4 + (uint64_t)(param_1 < param_3));
                    local_26 = 1;
                }
                local_48 = 1;
            } else {
                uint64_t local_50 = local_49 & 0x3f;
                uint64_t local_51 = (uint64_t)-(uint32_t)local_49 & 0x3f;
                uint64_t local_52 = param_2 >> local_51;
                uint64_t local_53 = (param_3 >> local_51) | (param_4 << local_50);
                uint64_t local_54 = (param_1 >> local_51) | (param_2 << local_50);
                uint64_t local_55 = LZCOUNT(local_53);
                uint64_t local_56 = local_55 & 0x3f;
                if (local_56 != 0) {
                    local_53 <<= local_56;
                    local_52 = (local_52 << local_56) | (local_54 >> ((uint64_t)-(uint32_t)local_55 & 0x3f));
                    local_54 <<= local_56;
                }
                uint64_t local_57 = local_53 >> 32;
                uint64_t local_58 = local_54 >> 32;
                uint8_t local_59 = local_57 == 0;
                uint64_t local_60 = local_59 ? 0 : local_52 / local_57;
                uint64_t local_61 = local_52 - local_60 * local_57;
                uint64_t local_62;
                uint32_t local_63;
                uint64_t local_64;
                do {
                    if (local_60 >> 32 == 0 && (local_58 | (local_61 << 32)) >= local_60 * (uint64_t)(uint32_t)local_53) {
                        local_62 = local_60;
                        local_63 = 0;
                    } else {
                        local_61 += local_57;
                        local_64 = local_60 - 1;
                        local_63 = local_61 >> 32 == 0;
                        local_62 = local_64;
                    }
                    local_60 = local_64;
                } while (local_63);
                uint64_t local_65 = (local_58 | (local_52 << 32)) - local_62 * local_53;
                uint64_t local_66 = local_59 ? 0 : local_65 / local_57;
                uint64_t local_67 = local_65 - local_66 * local_57;
                uint64_t local_68;
                uint32_t local_69;
                uint64_t local_70;
                do {
                    if (local_66 >> 32 == 0 && ((uint64_t)(uint32_t)local_54 | (local_67 << 32)) >= local_66 * (uint64_t)(uint32_t)local_53) {
                        local_68 = local_66;
                        local_69 = 0;
                    } else {
                        local_67 += local_57;
                        local_70 = local_66 - 1;
                        local_69 = local_67 >> 32 == 0;
                        local_68 = local_70;
                    }
                    local_66 = local_70;
                } while (local_69);
                local_71 = local_68 + (local_62 << 32);
                uint64_t local_72 = param_4 * local_71;
                uint64_t local_73 = local_72 + (uint64_t)(((unsigned __int128)param_3 * (unsigned __int128)local_71) >> 64);
                uint64_t local_74 = param_3 * local_71;
                uint8_t local_75;
                uint8_t local_76;
                if ((uint64_t)(((unsigned __int128)param_4 * (unsigned __int128)local_71) >> 64) != (uint64_t)INT_CARRY(local_72, (uint64_t)(((unsigned __int128)param_3 * (unsigned __int128)local_71) >> 64)) * 0xffffffffffffffff) {
                    local_75 = 0;
                    local_76 = 1;
                } else {
                    local_75 = local_73 == param_2;
                    local_76 = param_2 <= local_73;
                }
                uint32_t local_77;
                if (local_76 && !local_75) {
                    local_77 = 0;
                } else {
                    local_77 = local_73 != param_2 || local_74 <= param_1;
                }
                if (!local_77) {
                    local_73 += (uint64_t)(local_74 < param_3) * 0xffffffffffffffff - param_4;
                    local_71--;
                    local_74 -= param_3;
                }
                if (param_5 != 0) {
                    param_5->field_0 = param_1 - local_74;
                    param_5->field_8 = param_2 - (local_73 + (uint64_t)(param_1 < local_74));
                }
                local_48 = 2;
            }
        }
    } else {
        if (param_5 == 0) {
            local_48 = 2;
        } else {
            param_5->field_0 = param_1;
            param_5->field_8 = param_2;
            local_48 = 0;
        }
        local_24 = 0;
        local_71 = 0;
    }
    switch (local_48) {
    case 0:
        return local_24;
    case 1:
        return local_26;
    default:
        return local_71;
    }
}

uint64_t compiler_rt.udivmod.__udivti3(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    return compiler_rt.udivmod.udivmod__func_187(param_1, param_2, param_3, param_4, 0);
}

void FUN_01010ca0(uint64_t param_1)
{
}

uint64_t FUN_01010ca4(void)
{
    return (*(code *)DAT_01020e38)();
}
