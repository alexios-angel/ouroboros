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

/* Gives 1 only when 3x + y is 1000, y is below x and x xor y is 328. */
uint8_t gate(uint32_t x, uint32_t y)
{
    uint32_t local_1;
    uint8_t local_2;
    uint8_t local_3;

    if (x * 3 + y != 1000) {
        local_1 = 0;
    } else {
        if (y < x) {
            local_2 = (x ^ y) == 328;
            local_1 = 1;
        } else {
            local_1 = 0;
        }
    }
    switch (local_1) {
    case 0:
        local_3 = 0;
        break;
    default:
        local_3 = local_2;
    }
    return local_3;
}

/* Counts how many of the low eight bits are set. */
uint32_t low_bits(uint32_t value)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;

    local_1 = 0;
    local_2 = 0;
    while (1) {
        local_3 = local_2 + 1 - (uint32_t)(((value >> ((uint8_t)local_1 & 0x1f)) & 0x1) == 0);
        local_4 = local_1 + 1;
        if (local_1 == 7) break;
        local_1 = local_4;
        local_2 = local_3;
    }
    return local_3;
}

/* Gives 2 for an even number and 3 for an odd one; 99 cannot happen. */
uint64_t never(uint32_t x)
{
    uint64_t local_1;

    if (((uint8_t)x & 0x1) == 0) {
        local_1 = 2;
    } else {
        if (((x * x) & 0x3) != 1) {
            local_1 = 99;
        } else {
            local_1 = 3;
        }
    }
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint32_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint8_t local_7;

    if (1 < param_1) {
        local_1 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        if (param_1 <= 2) {
            local_2 = 0;
        } else {
            local_3 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 16), 0, 10);
            local_2 = (uint32_t)local_3;
        }
        local_4 = (uint32_t)local_1;
    } else {
        local_4 = 0;
        local_2 = 0;
    }
    local_5 = never(local_4);
    local_6 = low_bits(local_4);
    local_7 = gate(local_4, local_2);
    __printf_chk(2, "%d %d %d\n", (uint64_t)local_7, (uint64_t)local_6, (uint64_t)(uint32_t)local_5);
    return 0;
}

void _fini(void)
{
    return;
}
