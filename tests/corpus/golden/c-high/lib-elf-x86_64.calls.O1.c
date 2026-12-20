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
    return (*(code *)DAT_00103fa8)();
}

uint64_t FUN_00101030(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101040(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101050(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101060(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101070(void)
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

uint64_t length(void)
{
    return strlen("hello");
}

uint32_t copied(uint32_t param_1)
{
    return (uint32_t)(uint8_t)param_1 + (param_1 >> 24);
}

uint64_t fresh(void)
{
    uint64_t local_1 = malloc(4);
    uint64_t local_2 = malloc(4);
    *(uint32_t *)local_1 = 1;
    *(uint32_t *)local_2 = 2;
    free(local_1);
    free(local_2);
    return 3;
}

uint64_t stops(uint32_t param_1)
{
    uint64_t local_2;

    if (param_1 == 7) {
        local_2 = exit(1);
    } else {
        local_2 = (uint64_t)param_1;
    }
    return local_2;
}

uint8_t main(uint32_t param_1, uint64_t param_2)
{
    uint64_t local_1 = stops(param_1);
    uint64_t local_2 = fresh();
    uint32_t local_3 = copied(param_1);
    __printf_chk(2, "%d %d %d %d\n", (uint64_t)(uint32_t)length(), (uint64_t)local_3, (uint64_t)(uint32_t)local_2, (uint64_t)(uint32_t)local_1);
    return *(uint64_t *)param_2 == 0;
}

void _fini(void)
{
    return;
}
