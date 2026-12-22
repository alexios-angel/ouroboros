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

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;

    if (param_2 == 0) {
        local_1 = param_1;
    } else {
        local_2 = param_1;
        local_3 = param_2;
        do {
            local_4 = local_2 % local_3;
            local_2 = local_3;
            local_3 = local_4;
        } while (local_4 != 0);
        local_1 = local_2;
    }
    return local_1;
}

uint64_t flat_gcd(uint32_t param_1, uint64_t param_2)
{
    uint64_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint64_t local_6;
    uint32_t local_7;

    local_1 = (uint64_t)param_1;
    local_2 = 0;
    local_3 = param_2;
    do {
        local_5 = local_2 == 0xffffffff;
        if (!local_5) {
            if (local_2 == 1) {
                local_6 = (uint64_t)(uint32_t)local_3;
                local_7 = 0;
                local_3 = (uint32_t)local_1 % (uint32_t)local_3;
            } else {
                if (local_2 == 2) {
                    local_7 = 0xffffffff;
                } else {
                    local_7 = (uint32_t)((uint32_t)local_3 == 0) + 1;
                }
                local_6 = local_1;
            }
        }
        local_2 = local_7;
        local_4 = local_1;
        local_1 = local_6;
    } while (!local_5);
    return local_4;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint32_t flat_steps(uint32_t param_1)
{
    return (param_1 + 1) * 3 - 7;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint32_t local_7;

    if (1 < param_1) {
        local_1 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        local_2 = (uint32_t)local_1;
    } else {
        local_2 = 48;
    }
    local_3 = param_1 * 36;
    local_4 = flat_steps(local_2);
    local_5 = plain_steps(local_2);
    local_6 = flat_gcd(local_2, (uint64_t)local_3);
    local_7 = plain_gcd(local_2, local_3);
    __printf_chk(2, "%u %u %d %d\n", (uint64_t)local_7, (uint64_t)(uint32_t)local_6, (uint64_t)local_5, (uint64_t)local_4);
    return 0;
}

void _fini(void)
{
    return;
}
