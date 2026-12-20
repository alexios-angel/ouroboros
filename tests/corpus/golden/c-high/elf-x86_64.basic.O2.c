uint64_t _init(void)
{
    uint64_t local_1 = DAT_00103fe8;
    if (local_1 == 0) return local_1;
    return __gmon_start__();
}

uint64_t FUN_00101020(void)
{
    return (*(code *)DAT_00103fc0)();
}

uint64_t FUN_00101030(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101040(void)
{
    return FUN_00101020();
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    uint32_t local_2;
    uint64_t local_3;
    int32_t local_4;

    if (param_1 > 1) {
        uint64_t local_1 = strtol(*(uint64_t *)(param_2 + 8), 0, 10);
        local_2 = (uint32_t)local_1 == 0;
        local_3 = (int64_t)(int32_t)((uint32_t)local_1 + 1);
        local_4 = (uint32_t)local_1;
    } else {
        local_3 = 11;
        local_4 = 10;
        local_2 = 0;
    }
    uint64_t local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint32_t local_8;
    if (local_2) {
        local_5 = 0;
        local_6 = 0;
        local_7 = 0;
        local_8 = 0;
    } else {
        uint32_t local_10;
        do {
            if (((uint8_t)local_3 & 0x1) != 0) {
                uint64_t local_9 = local_3 * 3;
                local_3 = local_9 + 1;
                local_10 = local_9 != 0;
            } else {
                local_3 >>= 1;
                local_10 = local_3 != 1;
            }
        } while (local_10);
        if (local_4 <= 0) {
            local_8 = (uint32_t)(uint64_t)((int64_t)(((uint64_t)(uint32_t)((int64_t)local_4 >> 32) << 32) | ((uint64_t)(uint32_t)local_4)) % 8) > 7;
            local_5 = 0;
            local_6 = 0;
        } else {
            uint64_t local_11;
            uint32_t local_12;
            if (((uint8_t)local_4 & 0x1) == 0) {
                local_11 = 0;
                local_12 = 0;
            } else {
                local_12 = local_4 == 1;
                local_3 = 2;
                local_11 = 1;
            }
            if (local_12) {
                local_6 = 1;
            } else {
                uint32_t local_13;
                do {
                    local_6 = (uint32_t)(local_11 + 1 + local_3 * 2);
                    local_11 = (uint64_t)local_6;
                    local_13 = (uint32_t)local_3 + 2;
                    local_3 = (uint64_t)local_13;
                } while (local_13 != local_4 + 1);
            }
            local_5 = (uint64_t)(local_4 & 0x7);
            local_8 = 0;
        }
        local_7 = local_4;
    }
    uint32_t local_14;
    if (local_8) {
        local_14 = 0xffffffff;
        local_6 = 0;
        local_7 = local_4;
    } else {
        local_14 = ((uint32_t *)0x102040)[local_5];
    }
    uint64_t local_15 = fib(local_7);
    uint32_t local_16 = local_7 * 12;
    uint32_t local_17 = 18;
    uint64_t local_18;
    while (1) {
        local_18 = (uint64_t)local_17;
        uint32_t local_19 = local_16 % local_17;
        if (local_19 == 0) break;
        local_16 = local_17;
        local_17 = local_19;
    }
    __printf_chk(2, "gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", local_18, local_15, (uint64_t)local_14, (uint64_t)local_6);
    return 0;
}

void entry(void)
{
    uint8_t stack_8[2147483640];

    uint64_t local_1 = stack_8 & 0xfffffffffffffff0;
    uint64_t local_2 = local_1 - 8;
    *(uint64_t *)local_2 = in_RAX;
    *(uint64_t *)(local_1 - 16) = local_2;
    __libc_start_main(main, stack_0, stack_8, 0, 0);
}

uint64_t deregister_tm_clones(void)
{
    return 0x104010;
}

uint64_t register_tm_clones(void)
{
    return 0;
}

uint64_t __do_global_dtors_aux(void)
{
    if (completed.0 != 0) return in_RAX;
    if (DAT_00103ff8 != 0) {
        __cxa_finalize(__dso_handle);
    }
    uint64_t local_1 = deregister_tm_clones();
    completed.0 = 1;
    return local_1;
}

uint64_t frame_dummy(void)
{
    return register_tm_clones();
}

uint32_t gcd(uint32_t param_1, uint32_t param_2)
{
    if (param_2 == 0) return param_1;
    uint32_t local_1;
    do {
        local_1 = param_1 % param_2;
        param_1 = param_2;
        param_2 = local_1;
    } while (local_1 != 0);
    return param_1;
}

uint64_t fib(int32_t param_1)
{
    uint8_t frame_b8[136];

    uint32_t local_1 = param_1 - 1;
    if (param_1 <= 1) return (int64_t)param_1;
    uint32_t local_2 = param_1 - (local_1 & 0xfffffffe);
    uint64_t local_3;
    if (param_1 == local_2) {
        local_3 = 0;
    } else {
        uint32_t local_4 = param_1;
        uint64_t local_5 = frame_b8;
        local_3 = 0;
        uint64_t local_10;
        uint32_t local_11;
        uint32_t local_12;
        uint64_t local_15;
        uint64_t local_16;
        uint32_t local_17;
        uint64_t local_22;
        uint32_t local_23;
        uint64_t local_29;
        uint32_t local_30;
        uint64_t local_37;
        uint32_t local_38;
        uint32_t local_39;
        uint32_t local_45;
        uint32_t local_46;
        uint32_t local_48;
        uint32_t local_49;
        uint32_t local_50;
        uint32_t local_53;
        uint32_t local_58;
        uint64_t local_59;
        uint64_t local_60;
        uint32_t local_61;
        uint32_t local_62;
        uint64_t local_63;
        uint32_t local_64;
        uint64_t local_65;
        uint64_t local_66;
        uint64_t local_67;
        uint64_t local_68;
        uint64_t local_69;
        uint64_t local_70;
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
            uint64_t local_8 = (uint64_t)local_6;
            do {
                uint32_t local_9 = local_1 - 1;
                if (*(uint32_t *)(local_5 + 84) == local_1) {
                    local_10 = local_5;
                    local_4 = (uint32_t)local_8;
                    local_11 = 0;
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
                            local_17 = 0;
                        } else {
                            uint32_t local_18 = local_9 - 2;
                            *(uint64_t *)(local_5 + 56) = local_13;
                            *(uint32_t *)(local_5 + 68) = local_18;
                            *(uint32_t *)(local_5 + 92) = local_14 - (local_18 & 0xfffffffe);
                            uint64_t local_19 = 0;
                            uint32_t local_20 = (uint32_t)local_8;
                            do {
                                uint32_t local_21 = local_14 - 1;
                                if (*(uint32_t *)(local_5 + 92) == local_14) {
                                    local_22 = local_5;
                                    local_23 = 0;
                                } else {
                                    uint32_t local_24 = local_14 - 2;
                                    *(uint64_t *)(local_5 + 72) = local_19;
                                    *(uint32_t *)(local_5 + 80) = local_24;
                                    uint64_t local_25 = (uint64_t)local_20;
                                    uint64_t local_26 = (uint64_t)(local_21 - (local_24 & 0xfffffffe));
                                    uint64_t local_27 = 0;
                                    do {
                                        uint32_t local_28 = local_21 - 1;
                                        if (local_21 == (uint32_t)local_26) {
                                            local_20 = (uint32_t)local_25;
                                            local_29 = local_5;
                                            local_30 = 0;
                                        } else {
                                            uint32_t local_31 = local_21 - 2;
                                            uint64_t local_32 = (uint64_t)(local_28 - (local_31 & 0xfffffffe));
                                            uint64_t local_33 = 0;
                                            uint64_t local_34 = (uint64_t)local_12;
                                            uint64_t local_35 = (uint64_t)local_31;
                                            do {
                                                uint32_t local_36 = local_28 - 1;
                                                if (local_28 == (uint32_t)local_32) {
                                                    local_29 = local_5;
                                                    local_37 = local_26;
                                                    local_12 = (uint32_t)local_34;
                                                    local_38 = (uint32_t)local_35;
                                                    local_39 = 0;
                                                } else {
                                                    uint32_t local_40 = local_28 - 2;
                                                    *(uint32_t *)(local_5 + 16) = local_28 - 4;
                                                    *(uint32_t *)(local_5 + 40) = local_36 - (local_40 & 0xfffffffe);
                                                    uint32_t local_41 = local_28 - 3;
                                                    uint64_t local_42 = 0;
                                                    uint32_t local_43 = local_28 - 5;
                                                    uint64_t local_44 = (uint64_t)local_40;
                                                    do {
                                                        if (local_36 == *(uint32_t *)(local_5 + 40)) {
                                                            local_29 = local_5;
                                                            local_37 = local_26;
                                                            local_45 = (uint32_t)local_44;
                                                            local_46 = 0;
                                                        } else {
                                                            *(uint32_t *)(local_5 + 32) = local_36;
                                                            *(uint64_t *)(local_5 + 24) = local_3;
                                                            uint32_t local_47 = *(uint32_t *)(local_5 + 16);
                                                            *(uint32_t *)(local_5 + 36) = (uint32_t)local_34;
                                                            *(uint32_t *)(local_5 + 20) = local_36 - 4 - (local_41 & 0xfffffffe);
                                                            *(uint64_t *)(local_5 + 8) = 0;
                                                            *(uint32_t *)(local_5 + 44) = local_36 - 6 - (local_47 & 0xfffffffe);
                                                            if (*(uint32_t *)(local_5 + 20) == local_43) {
                                                                local_48 = (uint32_t)local_25;
                                                                local_49 = (uint32_t)local_35;
                                                                local_50 = 0;
                                                            } else {
                                                                local_48 = (uint32_t)local_25;
                                                                uint32_t local_51 = local_43 + 2;
                                                                local_49 = (uint32_t)local_35;
                                                                uint32_t local_52 = (uint32_t)local_32;
                                                                local_53 = local_43;
                                                                uint32_t local_54 = (uint32_t)local_44;
                                                                while (1) {
                                                                    uint64_t local_55 = 0;
                                                                    while (1) {
                                                                        *(uint32_t *)(local_5 + 124) = local_54;
                                                                        uint32_t local_56 = local_51 - 2;
                                                                        *(uint32_t *)(local_5 + 120) = local_48;
                                                                        *(uint32_t *)(local_5 + 116) = local_49;
                                                                        *(uint32_t *)(local_5 + 112) = local_43;
                                                                        *(uint32_t *)(local_5 + 108) = local_53;
                                                                        *(uint32_t *)(local_5 + 104) = local_52;
                                                                        *(uint64_t *)(local_5 + 96) = local_42;
                                                                        uint64_t local_57 = fib(local_51 - 1);
                                                                        local_42 = *(uint64_t *)(local_5 + 96);
                                                                        local_52 = *(uint32_t *)(local_5 + 104);
                                                                        local_32 = (uint64_t)local_52;
                                                                        local_55 += local_57;
                                                                        local_53 = *(uint32_t *)(local_5 + 108);
                                                                        local_58 = *(uint32_t *)(local_5 + 112);
                                                                        local_49 = *(uint32_t *)(local_5 + 116);
                                                                        local_59 = (uint64_t)local_49;
                                                                        local_48 = *(uint32_t *)(local_5 + 120);
                                                                        local_60 = (uint64_t)local_48;
                                                                        local_54 = *(uint32_t *)(local_5 + 124);
                                                                        local_44 = (uint64_t)local_54;
                                                                        if (local_51 == 3 || INT_SBORROW(local_56, 1) != ((int32_t)(local_51 - 3) < 0)) break;
                                                                        local_43 = local_58;
                                                                        local_51 = local_56;
                                                                    }
                                                                    *(uint64_t *)(local_5 + 8) += (uint64_t)(local_58 & 0x1) + local_55;
                                                                    local_43 = local_58 - 2;
                                                                    if (*(uint32_t *)(local_5 + 44) == local_43) {
                                                                        local_61 = 2;
                                                                        local_62 = 0;
                                                                    } else if (*(uint32_t *)(local_5 + 20) != local_43) {
                                                                        local_61 = 0;
                                                                        local_62 = 1;
                                                                    } else {
                                                                        local_61 = 1;
                                                                        local_62 = 0;
                                                                    }
                                                                    if (!local_62) break;
                                                                    local_51 = local_58;
                                                                }
                                                                switch (local_61) {
                                                                case 1:
                                                                    local_50 = 0;
                                                                    break;
                                                                default:
                                                                    local_63 = (int64_t)(int32_t)(local_58 + 1) + *(uint64_t *)(local_5 + 8);
                                                                    local_64 = *(uint32_t *)(local_5 + 32);
                                                                    local_65 = *(uint64_t *)(local_5 + 24);
                                                                    local_66 = (uint64_t)*(uint32_t *)(local_5 + 36);
                                                                    local_50 = 1;
                                                                }
                                                                local_43 = local_53;
                                                                local_67 = local_5;
                                                                local_68 = local_42;
                                                                local_69 = local_32;
                                                                local_70 = local_44;
                                                            }
                                                            if (local_50) {
                                                                local_71 = local_63;
                                                                local_72 = local_64;
                                                                local_25 = local_60;
                                                                local_5 = local_67;
                                                                local_3 = local_65;
                                                                local_42 = local_68;
                                                                local_32 = local_69;
                                                                local_43 = local_53;
                                                                local_44 = local_70;
                                                                local_34 = local_66;
                                                                local_35 = local_59;
                                                            } else {
                                                                local_71 = *(uint64_t *)(local_5 + 8) + 1;
                                                                local_72 = *(uint32_t *)(local_5 + 32);
                                                                local_25 = (uint64_t)local_48;
                                                                local_3 = *(uint64_t *)(local_5 + 24);
                                                                local_34 = (uint64_t)*(uint32_t *)(local_5 + 36);
                                                                local_35 = (uint64_t)local_49;
                                                            }
                                                            *(uint32_t *)(local_5 + 16) -= 2;
                                                            local_42 += local_71;
                                                            local_46 = local_72 != 3;
                                                            local_41 -= 2;
                                                            local_73 = local_72 - 2;
                                                            local_74 = local_5;
                                                            local_43 -= 2;
                                                            local_29 = local_5;
                                                            local_37 = (uint64_t)(uint32_t)local_26;
                                                            local_26 = (uint64_t)(uint32_t)local_26;
                                                            local_45 = (uint32_t)local_44;
                                                        }
                                                        local_36 = local_73;
                                                        local_5 = local_74;
                                                    } while (local_46);
                                                    local_33 += local_42 + 1;
                                                    local_39 = local_45 != 1;
                                                    local_5 = local_29;
                                                    local_26 = local_37;
                                                    local_75 = local_32;
                                                    local_12 = (uint32_t)local_34;
                                                    local_38 = (uint32_t)local_35;
                                                }
                                                local_28 = local_45;
                                                local_32 = local_75;
                                            } while (local_39);
                                            local_27 += local_33 + 1;
                                            local_30 = local_38 != 1;
                                            local_5 = local_29;
                                            local_20 = (uint32_t)local_25;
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
                            local_8 = (uint64_t)local_20;
                            local_15 = local_22;
                            local_16 = (uint64_t)local_20;
                        }
                        local_9 = local_77;
                        local_5 = local_22;
                    } while (local_17);
                    local_7 = *(uint64_t *)(local_15 + 48) + (local_13 + 1);
                    local_11 = local_12 != 1;
                    local_8 = local_16;
                    local_10 = local_15;
                    local_4 = (uint32_t)local_16;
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

uint64_t classify(uint32_t param_1)
{
    return param_1 > 7 ? 0xffffffff : (uint64_t)((uint32_t *)0x102040)[param_1];
}

uint32_t sum_to(int32_t param_1)
{
    if (param_1 <= 0) return 0;
    uint64_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    if ((param_1 & 0x1) == 0) {
        local_1 = 1;
        local_2 = 0;
        local_3 = 0;
    } else {
        local_3 = param_1 == 1;
        local_1 = 2;
        local_2 = 1;
    }
    if (local_3) return 1;
    uint32_t local_4;
    uint32_t local_5;
    do {
        local_4 = (uint32_t)(local_2 + 1 + local_1 * 2);
        local_2 = (uint64_t)local_4;
        local_5 = (uint32_t)local_1 + 2;
        local_1 = (uint64_t)local_5;
    } while (local_5 != param_1 + 1);
    return local_4;
}

uint64_t collatz(uint64_t param_1)
{
    if (param_1 == 1) return 0;
    uint32_t local_1 = 0;
    uint32_t local_3;
    uint64_t local_4;
    do {
        if (((uint8_t)param_1 & 0x1) != 0) {
            uint64_t local_2 = param_1 * 3;
            local_1++;
            local_3 = local_2 != 0;
            param_1 = local_2 + 1;
            local_4 = (uint64_t)local_1;
        } else {
            param_1 >>= 1;
            local_1++;
            local_3 = param_1 != 1;
            local_4 = (uint64_t)local_1;
        }
    } while (local_3);
    return local_4;
}

void _fini(void)
{
}
