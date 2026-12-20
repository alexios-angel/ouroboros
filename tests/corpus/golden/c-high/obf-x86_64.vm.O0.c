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

    local_1 = (*(code *)DAT_00103fb8)();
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

uint64_t FUN_00101050(void)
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

    local_1 = stack_8 & 0xfffffffffffffff0;
    local_2 = local_1 - 8;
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
    uint64_t local_2;

    if (completed.0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        local_2 = deregister_tm_clones();
        completed.0 = 1;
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

uint64_t vm_run(uint64_t param_1, uint32_t param_2, uint64_t param_3)
{
    uint32_t frame_28;
    uint64_t local_1;
    uint8_t local_2;
    uint64_t local_3;
    int8_t local_4;
    uint64_t local_5;
    uint64_t local_6;
    uint64_t local_7;

    /* not structured: a computed jump is not resolved */
    goto L1;
L1:
    frame_28 = param_2;
    local_1 = param_1;
    goto L2;
L2:
    local_2 = *(uint8_t *)local_1;
    if (8 < (uint32_t)local_2) {
        goto L3;
    } else {
        goto L4;
    }
L4:
    goto *((int64_t)(int32_t)((uint32_t *)0x102010)[local_2] + 0x102010);
L5:
    goto L6;
L7:
    goto L8;
L9:
    goto L10;
L11:
    goto L12;
L13:
    goto L14;
L15:
    goto L16;
L17:
    goto L18;
L19:
    goto L20;
L21:
    goto L22;
L22:
    ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = (uint32_t)*(uint8_t *)(local_1 + 2);
    local_3 = local_1 + 3;
    goto L23;
L20:
    ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
    local_3 = local_1 + 3;
    goto L23;
L18:
    ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)] + ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)];
    local_3 = local_1 + 3;
    goto L23;
L16:
    ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] - ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
    local_3 = local_1 + 3;
    goto L23;
L14:
    ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] * ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
    local_3 = local_1 + 3;
    goto L23;
L12:
    ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] % ((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
    local_3 = local_1 + 3;
    goto L23;
L10:
    local_4 = *(uint8_t *)(local_1 + 2);
    local_5 = local_1 + 3;
    if (((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] != 0) {
        local_6 = local_5;
        goto L24;
    } else {
        goto L25;
    }
L25:
    local_6 = local_5 + (int64_t)local_4;
    goto L24;
L8:
    local_3 = local_1 + 1 + (int64_t)(int32_t)((int32_t)(int8_t)*(uint8_t *)(local_1 + 1) + 1);
    goto L23;
L6:
    local_7 = (uint64_t)((uint32_t *)&frame_28)[(int64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)];
    goto L26;
L3:
    local_7 = 0;
    goto L26;
L24:
    local_3 = local_6;
    goto L23;
L23:
    local_1 = local_3;
    goto L2;
L26:
    goto L27;
L27:
    return local_7;
}

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;

    local_1 = param_2;
    local_2 = param_1;
    while (local_1 != 0) {
        local_3 = local_2 % local_1;
        local_2 = local_1;
        local_1 = local_3;
    }
    return local_2;
}

uint64_t virt_gcd(uint32_t param_1, uint32_t param_2)
{
    uint64_t local_1;

    local_1 = vm_run(&code_gcd, param_1, (uint64_t)param_2);
    return local_1;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint64_t virt_steps(uint32_t param_1)
{
    uint64_t local_1;

    local_1 = vm_run(&code_steps, param_1, 0);
    return local_1;
}

uint32_t plain_triple(uint32_t param_1)
{
    uint32_t local_1;
    uint32_t local_2;

    local_1 = 0;
    local_2 = 3;
    while (local_2 != 0) {
        local_1 = local_1 + param_1;
        local_2 = local_2 - 1;
    }
    return local_1;
}

uint64_t virt_triple(uint32_t param_1)
{
    uint64_t local_1;

    local_1 = vm_run(&code_triple, param_1, 0);
    return local_1;
}

uint64_t main(int32_t param_1, uint64_t param_2)
{
    uint32_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint32_t local_8;

    if (param_1 <= 1) {
        local_1 = 48;
    } else {
        local_2 = atoi(*(uint64_t *)(param_2 + 8));
        local_1 = (uint32_t)local_2;
    }
    local_3 = param_1 * 36;
    virt_triple(local_1);
    local_4 = plain_triple(local_1);
    local_5 = virt_steps(local_1);
    local_6 = plain_steps(local_1);
    local_7 = virt_gcd(local_1, local_3);
    local_8 = plain_gcd(local_1, local_3);
    printf("%u %u %u %u %u %u\n", (uint64_t)local_8, (uint64_t)(uint32_t)local_7, (uint64_t)local_6, (uint64_t)(uint32_t)local_5, (uint64_t)local_4);
    return 0;
}

void _fini(void)
{
    return;
}
