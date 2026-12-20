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
    uint64_t local_2 = deregister_tm_clones();
    completed.0 = 1;
    return local_2;
}

uint64_t frame_dummy(void)
{
    return register_tm_clones();
}

uint64_t say(uint64_t param_1, uint32_t param_2)
{
    return __printf_chk(2, "%s %u\n", param_1, (uint64_t)param_2);
}

uint64_t masked(uint32_t param_1)
{
    switch (param_1 & 0x7) {
    case 0:
        return say("zero", param_1);
    case 1:
        return say("one", param_1 + 1);
    case 2:
        return say("two", param_1 + param_1);
    case 3:
        return say("three", param_1 - 3);
    case 4:
        return say("four", param_1 ^ 0x4);
    case 5:
        return say("five", (uint32_t)(((uint64_t)param_1 * 0xcccccccd) >> 34));
    case 6:
        return say("six", param_1 << 6);
    default:
        return say("seven", param_1 - ((((param_1 - (uint32_t)(((uint64_t)param_1 * 0x24924925) >> 32)) >> 1) + (uint32_t)(((uint64_t)param_1 * 0x24924925) >> 32)) >> 2) * 7);
    }
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    uint32_t local_2;

    if (1 < param_1) {
        local_2 = (uint32_t)strtol(*(uint64_t *)(param_2 + 8), 0, 10);
    } else {
        local_2 = 0;
    }
    masked(local_2);
    return 0;
}

void _fini(void)
{
}
