uint64_t _init(void)
{
    uint64_t local_1 = DAT_00103fe8;
    uint64_t local_2;
    if (local_1 == 0) {
        local_2 = local_1;
    } else {
        local_2 = __gmon_start__();
    }
    return local_2;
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
    uint64_t local_1;

    if (completed.0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        uint64_t local_2 = deregister_tm_clones();
        completed.0 = 1;
        local_1 = local_2;
    }
    return local_1;
}

uint64_t frame_dummy(void)
{
    return register_tm_clones();
}

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1 = param_2;
    uint32_t local_2 = param_1;
    while (local_1 != 0) {
        uint32_t local_3 = local_2 % local_1;
        local_2 = local_1;
        local_1 = local_3;
    }
    return local_2;
}

uint32_t flat_gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1 = param_2;
    uint32_t local_2 = param_1;
    uint32_t local_3;
    uint8_t local_4;
    uint32_t local_5;
    do {
        local_4 = local_1 == 0;
        if (!local_4) {
            local_5 = local_2 % local_1;
        }
        local_3 = local_2;
        local_2 = local_1;
        local_1 = local_5;
    } while (!local_4);
    return local_3;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint32_t flat_steps(uint32_t param_1)
{
    return (param_1 + 1) * 3 - 7;
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    uint32_t local_1;

    if (param_1 <= 1) {
        local_1 = 48;
    } else {
        local_1 = (uint32_t)atoi(*(uint64_t *)(param_2 + 8));
    }
    uint32_t local_3 = param_1 * 36;
    uint32_t local_4 = flat_steps(local_1);
    uint32_t local_5 = plain_steps(local_1);
    uint32_t local_6 = flat_gcd(local_1, local_3);
    printf("%u %u %d %d\n", (uint64_t)plain_gcd(local_1, local_3), (uint64_t)local_6, (uint64_t)local_5, (uint64_t)local_4);
    return 0;
}

void _fini(void)
{
    return;
}
