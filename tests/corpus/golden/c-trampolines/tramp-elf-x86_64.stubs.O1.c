uint64_t _init(void)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = DAT_00403fe0;
    if (local_1 == 0) {
        local_2 = local_1;
    } else {
        local_3 = __gmon_start__();
        local_2 = local_3;
    }
    return local_2;
}

uint64_t FUN_00401020(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_00403ff8)();
    return local_1;
}

uint64_t FUN_00401030(void)
{
    uint64_t local_1;

    local_1 = FUN_00401020();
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

void _dl_relocate_static_pie(void)
{
    return;
}

uint64_t deregister_tm_clones(void)
{
    return 0x404018;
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

uint32_t slot_triple(uint32_t param_1)
{
    uint32_t local_1;

    local_1 = triple(param_1);
    return local_1;
}

uint32_t shift_stub(uint32_t param_1)
{
    uint32_t local_1;

    local_1 = triple(param_1 + 1);
    return local_1;
}

uint64_t ring_a(void)
{
    uint64_t local_1;

    local_1 = ring_b();
    return local_1;
}

uint64_t ring_b(void)
{
    uint64_t local_1;

    local_1 = ring_a();
    return local_1;
}

uint64_t detoured(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))&landing)();
    return local_1;
}

uint32_t triple(uint32_t param_1)
{
    return param_1 * 3 + 1;
}

uint32_t square(uint32_t param_1)
{
    return param_1 * param_1;
}

int main(int param_1)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint64_t local_9;
    uint64_t local_10;
    uint32_t local_11;

    local_1 = slot_triple(param_1);
    local_2 = square(param_1);
    local_3 = triple(param_1);
    local_4 = triple(param_1);
    local_5 = triple(param_1);
    local_6 = shift_stub(param_1);
    local_7 = local_4 + local_5 + local_6 + (local_1 + local_2 + local_3);
    if (100 < param_1) {
        local_8 = ring_a();
        local_9 = ring_b();
        local_10 = detoured();
        local_11 = local_7 + ((uint32_t)local_8 + (uint32_t)local_9 + (uint32_t)local_10);
    } else {
        local_11 = local_7;
    }
    __printf_chk(2, (char *)0x402004, (uint64_t)local_11);
    return 0;
}

void _fini(void)
{
    return;
}
