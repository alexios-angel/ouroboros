uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

uint64_t gcd(uint64_t param_1, uint32_t param_2)
{
    if (param_2 == 0) return param_1;
    uint32_t local_1 = (uint32_t)param_1;
    uint64_t local_3;
    while (1) {
        uint32_t local_2 = param_2 == 0 ? 0 : local_1 / param_2;
        local_3 = (uint64_t)param_2;
        uint32_t local_4 = local_2 * param_2;
        uint32_t local_5 = local_1 - local_4;
        if (local_1 == local_4) break;
        local_1 = param_2;
        param_2 = local_5;
    }
    return local_3;
}

uint64_t fib(int32_t param_1)
{
    uint64_t local_2;

    if (param_1 >= 2) {
        uint32_t local_1 = param_1;
        local_2 = 0;
        bool local_4;
        do {
            uint64_t local_3 = fib(local_1 - 1);
            local_4 = local_1 >= 4;
            local_1 -= 2;
            local_2 += local_3;
        } while (local_4);
        param_1 = local_1;
    } else {
        local_2 = 0;
    }
    return local_2 + (int64_t)param_1;
}

uint32_t classify(uint32_t param_1)
{
    return param_1 > 7 ? 0xffffffff : ((uint32_t *)0x100046c)[param_1];
}

uint32_t sum_to(int32_t param_1)
{
    return param_1 < 1 ? 0 : (param_1 << 1) + (uint32_t)(((uint64_t)(param_1 - 1) * (uint64_t)(param_1 - 2)) >> 1) - 1;
}

uint32_t collatz(uint64_t param_1)
{
    if (param_1 == 1) return 0;
    uint32_t local_1 = 0;
    do {
        local_1++;
        param_1 = (param_1 & 0x1) == 0 ? param_1 >> 1 : param_1 * 3 + 1;
    } while (param_1 != 1);
    return local_1;
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    int32_t local_1;

    if (param_1 < 2) {
        local_1 = 10;
    } else {
        local_1 = (uint32_t)strtol(*(uint64_t *)(param_2 + 8), 0, 10);
    }
    uint32_t local_2 = local_1 * 12;
    uint32_t local_3 = 18;
    uint64_t local_4;
    while (1) {
        local_4 = (uint64_t)local_3;
        uint32_t local_5 = (local_3 == 0 ? 0 : local_2 / local_3) * local_3;
        uint32_t local_6 = local_2 - local_5;
        if (local_2 == local_5) break;
        local_2 = local_3;
        local_3 = local_6;
    }
    uint64_t local_7 = fib(local_1);
    int32_t local_8 = 0 - local_1;
    uint32_t local_9 = local_8 < 0 ? local_1 & 0x7 : -(local_8 & 0x7);
    uint32_t local_10;
    uint64_t local_11;
    uint32_t local_12;
    uint64_t local_13;
    if (local_9 >> 31 != 0) {
        local_10 = local_1 < 1;
        local_11 = 0xffffffff;
        local_12 = local_1 - 1;
        local_13 = 0xffffffff;
    } else {
        uint32_t local_14 = ((uint32_t *)0x100046c)[local_9];
        local_10 = local_1 < 1;
        local_11 = (uint64_t)local_14;
        local_12 = local_1 - 1;
        local_13 = (uint64_t)local_14;
    }
    uint32_t local_15;
    uint64_t local_16;
    uint64_t local_17;
    uint64_t local_18;
    if (local_10) {
        local_15 = local_1 != 0;
        local_16 = 0;
        local_17 = 0;
        local_11 = local_13;
        local_18 = 0;
    } else {
        local_18 = (uint64_t)((local_1 << 1) + (uint32_t)(((uint64_t)local_12 * (uint64_t)(local_1 - 2)) >> 1) - 1);
        local_15 = 1;
    }
    if (local_15) {
        uint32_t local_19 = 0;
        uint64_t local_20 = (int64_t)(int32_t)(local_1 + 1);
        do {
            local_19++;
            local_17 = (uint64_t)local_19;
            local_20 = (local_20 & 0x1) == 0 ? local_20 >> 1 : local_20 * 3 + 1;
        } while (local_20 != 1);
    } else {
        local_11 = local_13;
        local_18 = local_16;
    }
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", local_4, local_7, local_11, local_18, local_17);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
}

uint64_t FUN_01010894(void)
{
    return (*(code *)DAT_01020a38)();
}
