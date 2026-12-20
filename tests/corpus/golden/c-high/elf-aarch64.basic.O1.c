uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

uint64_t gcd(uint64_t param_1, uint32_t param_2)
{
    uint64_t local_1;

    if (param_2 == 0) {
        local_1 = param_1;
    } else {
        uint32_t local_2 = (uint32_t)param_1;
        uint32_t local_3 = param_2;
        uint64_t local_5;
        while (1) {
            uint32_t local_4 = local_3 == 0 ? 0 : local_2 / local_3;
            local_5 = (uint64_t)local_3;
            uint32_t local_6 = local_4 * local_3;
            uint32_t local_7 = local_2 - local_6;
            if (local_2 == local_6) break;
            local_2 = local_3;
            local_3 = local_7;
        }
        local_1 = local_5;
    }
    return local_1;
}

uint64_t fib(int32_t param_1)
{
    int32_t local_5;
    uint64_t local_6;

    if (2 <= param_1) {
        uint32_t local_1 = param_1;
        uint64_t local_2 = 0;
        bool local_4;
        do {
            uint64_t local_3 = fib(local_1 - 1);
            local_4 = 4 <= local_1;
            local_1 -= 2;
            local_2 += local_3;
        } while (local_4);
        local_5 = local_1;
        local_6 = local_2;
    } else {
        local_5 = param_1;
        local_6 = 0;
    }
    return local_6 + (int64_t)local_5;
}

uint32_t classify(uint32_t param_1)
{
    return 7 < param_1 ? 0xffffffff : ((uint32_t *)0x100046c)[param_1];
}

uint32_t sum_to(int32_t param_1)
{
    return param_1 < 1 ? 0 : (param_1 << 1) + (uint32_t)(((uint64_t)(param_1 - 1) * (uint64_t)(param_1 - 2)) >> 1) - 1;
}

uint32_t collatz(uint64_t param_1)
{
    uint32_t local_5;

    if (param_1 != 1) {
        uint64_t local_1 = param_1;
        uint32_t local_2 = 0;
        uint32_t local_3;
        while (1) {
            local_3 = local_2 + 1;
            uint64_t local_4 = (local_1 & 0x1) == 0 ? local_1 >> 1 : local_1 * 3 + 1;
            if (local_4 == 1) break;
            local_1 = local_4;
            local_2 = local_3;
        }
        local_5 = local_3;
    } else {
        local_5 = 0;
    }
    return local_5;
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    int32_t local_1;

    if (param_1 < 2) {
        local_1 = 10;
    } else {
        local_1 = (uint32_t)strtol(*(uint64_t *)(param_2 + 8), 0, 10);
    }
    uint32_t local_3 = local_1 * 12;
    uint32_t local_4 = 18;
    uint64_t local_5;
    while (1) {
        local_5 = (uint64_t)local_4;
        uint32_t local_7 = (local_4 == 0 ? 0 : local_3 / local_4) * local_4;
        uint32_t local_8 = local_3 - local_7;
        if (local_3 == local_7) break;
        local_3 = local_4;
        local_4 = local_8;
    }
    uint64_t local_9 = fib(local_1);
    int32_t local_10 = 0 - local_1;
    uint32_t local_11 = local_10 < 0 ? local_1 & 0x7 : -(local_10 & 0x7);
    uint32_t local_12;
    uint64_t local_13;
    uint32_t local_14;
    uint64_t local_15;
    if (local_11 >> 31 != 0) {
        local_12 = 1 > local_1;
        local_13 = 0xffffffff;
        local_14 = local_1 - 1;
        local_15 = 0xffffffff;
    } else {
        uint32_t local_16 = ((uint32_t *)0x100046c)[local_11];
        local_12 = local_1 < 1;
        local_13 = (uint64_t)local_16;
        local_14 = local_1 - 1;
        local_15 = (uint64_t)local_16;
    }
    uint64_t local_17;
    uint64_t local_18;
    uint32_t local_19;
    uint64_t local_20;
    uint64_t local_21;
    switch (local_12) {
    case 0:
        local_17 = local_13;
        local_18 = (uint64_t)((local_1 << 1) + (uint32_t)(((uint64_t)local_14 * (uint64_t)(local_1 - 2)) >> 1) - 1);
        local_19 = 1;
        break;
    default:
        local_19 = local_1 != 0;
        local_20 = 0;
        local_21 = 0;
        local_17 = local_15;
        local_18 = 0;
    }
    uint64_t local_22;
    uint64_t local_23;
    uint64_t local_24;
    switch (local_19) {
    case 0:
        local_22 = local_15;
        local_23 = local_20;
        local_24 = local_21;
        break;
    default:
        {
            uint32_t local_25 = 0;
            uint64_t local_26 = (int64_t)(int32_t)(local_1 + 1);
            uint64_t local_28;
            while (1) {
                uint32_t local_27 = local_25 + 1;
                local_28 = (uint64_t)local_27;
                uint64_t local_29 = (local_26 & 0x1) == 0 ? local_26 >> 1 : local_26 * 3 + 1;
                if (local_29 == 1) break;
                local_25 = local_27;
                local_26 = local_29;
            }
            local_22 = local_17;
            local_23 = local_18;
            local_24 = local_28;
        }
    }
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", local_5, local_9, local_22, local_23, local_24);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010894(void)
{
    return (*(code *)DAT_01020a38)();
}
