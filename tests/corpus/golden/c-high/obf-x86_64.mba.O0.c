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

uint32_t mba_add(uint32_t param_1, uint32_t param_2)
{
    return param_1 + param_2;
}

uint32_t mba_sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mba_xor(uint32_t param_1, uint32_t param_2)
{
    return param_1 ^ param_2;
}

uint32_t mba_or(uint32_t param_1, uint32_t param_2)
{
    return param_1 | param_2;
}

uint64_t mba_long(uint64_t param_1, uint64_t param_2)
{
    return (param_1 & param_2) * 4;
}

uint32_t mba_three(uint32_t param_1, uint32_t param_2, uint32_t param_3)
{
    return param_3 + (param_1 + param_2);
}

uint64_t opaque_even(uint64_t param_1)
{
    return 1;
}

uint64_t opaque_square(uint64_t param_1)
{
    return 5;
}

uint64_t main(int32_t param_1, uint64_t *param_2)
{
    uint32_t local_1;

    if (param_1 <= 1) {
        local_1 = 7;
    } else {
        local_1 = atoi(param_2[1]);
    }
    uint32_t local_2 = param_1 * 3;
    uint32_t local_3 = opaque_square((uint64_t)local_2);
    uint32_t local_4 = opaque_even((uint64_t)local_1);
    uint32_t local_5 = mba_three(local_1, local_2, 5);
    uint64_t local_6 = mba_long((uint64_t)local_1, (uint64_t)local_2);
    uint32_t local_7 = mba_or(local_1, local_2);
    uint32_t local_8 = mba_xor(local_1, local_2);
    uint32_t local_9 = mba_sub(local_1, local_2);
    printf("%u %u %u %u %lu %u %d %d\n", mba_add(local_1, local_2), local_9, local_8, local_7, local_6, local_5, local_4, local_3);
    return 0;
}

void _fini(void)
{
}
