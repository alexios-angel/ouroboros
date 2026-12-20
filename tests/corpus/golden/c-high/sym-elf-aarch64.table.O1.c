uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

uint64_t masked(uint32_t param_1)
{
    int32_t local_1 = param_1 & 0x7;
    if (local_1 > 3) {
        if (local_1 > 5) {
            if (local_1 != 6) return printf("seven");
            return printf("six");
        }
        if (local_1 != 4) return printf("five");
        return printf("four");
    }
    if (local_1 > 1) {
        if (local_1 != 2) return printf("three");
        return printf("two");
    }
    if (local_1 != 0) return printf("one");
    return printf("zero");
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    uint32_t local_1;

    if (param_1 < 2) {
        local_1 = 0;
    } else {
        local_1 = (uint32_t)strtol(*(uint64_t *)(param_2 + 8), 0, 10);
    }
    masked(local_1);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
}

void FUN_01010740(uint64_t param_1)
{
}

uint64_t FUN_01010744(void)
{
    return (*(code *)DAT_010208e8)();
}
