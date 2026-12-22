uint64_t _init(void)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = DAT_00103fe8;
    if (local_1 == 0) {
        local_2 = local_1;
    } else {
        local_3 = __gmon_start__();
        local_2 = local_3;
    }
    return local_2;
}

uint64_t FUN_00101020(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_00103fc0)();
    return local_1;
}

uint64_t FUN_00101030(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101040(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

void entry(void)
{
    uint8_t stack_8[2147483640];
    uint64_t local_1;
    uint64_t local_2;
    uint64_t in_RAX;
    uint64_t stack_0;

    local_1 = (uint64_t)stack_8 & 0xfffffffffffffff0;
    local_2 = local_1 - 8;
    *(uint64_t *)local_2 = in_RAX;
    *(uint64_t *)(local_1 - 16) = local_2;
    __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, 0, 0);
}

uint64_t deregister_tm_clones(void)
{
    return (uint64_t)&completed_0;
}

uint64_t register_tm_clones(void)
{
    return 0;
}

uint64_t __do_global_dtors_aux(void)
{
    uint64_t local_1;
    uint64_t in_RAX;
    uint64_t local_2;

    if (completed_0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        local_2 = deregister_tm_clones();
        completed_0 = 1;
        local_1 = local_2;
    }
    return local_1;
}

uint64_t frame_dummy(void)
{
    uint64_t local_1;

    local_1 = register_tm_clones();
    return local_1;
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

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint32_t local_9;
    uint32_t local_10;
    uint32_t local_11;

    if (param_1 <= 1) {
        local_1 = 7;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)param_2 + 8));
        local_1 = local_2;
    }
    local_3 = param_1 * 3;
    local_4 = opaque_square((uint64_t)local_3);
    local_5 = opaque_even((uint64_t)local_1);
    local_6 = mba_three(local_1, local_3, 5);
    local_7 = mba_long((uint64_t)local_1, (uint64_t)local_3);
    local_8 = mba_or(local_1, local_3);
    local_9 = mba_xor(local_1, local_3);
    local_10 = mba_sub(local_1, local_3);
    local_11 = mba_add(local_1, local_3);
    printf("%u %u %u %u %lu %u %d %d\n", (uint64_t)local_11, (uint64_t)local_10, (uint64_t)local_9, (uint64_t)local_8, local_7, local_6, (uint32_t)local_5, (uint32_t)local_4);
    return 0;
}

void _fini(void)
{
    return;
}
