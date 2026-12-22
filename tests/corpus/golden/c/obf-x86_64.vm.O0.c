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

    local_1 = ((uint64_t (*)(void))DAT_00103fb8)();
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

uint64_t vm_run(uint64_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint8_t frame_28[24];
    uint64_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    int8_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint32_t local_9;
    uint64_t local_10;

    *(uint32_t *)frame_28 = param_2;
    ((uint32_t *)frame_28)[1] = param_3;
    ((uint32_t *)frame_28)[2] = 0;
    ((uint32_t *)frame_28)[3] = 0;
    local_1 = param_1;
    do {
        switch (*(uint8_t *)local_1) {
        case 0:
            ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = (uint32_t)*(uint8_t *)(local_1 + 2);
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 1:
            ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 2:
            ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)] + ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 3:
            ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] - ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 4:
            ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] * ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 5:
            ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] % ((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 6:
            local_6 = *(uint8_t *)(local_1 + 2);
            local_7 = local_1 + 3;
            if (((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] != 0) {
                local_4 = local_7;
            } else {
                local_4 = local_7 + (uint64_t)local_6;
            }
            local_5 = 1;
            break;
        case 7:
            local_4 = local_1 + 1 + (uint64_t)(int32_t)((uint32_t)(int8_t)*(uint8_t *)(local_1 + 1) + 1);
            local_5 = 1;
            break;
        case 8:
            local_8 = 2;
            local_5 = 0;
            break;
        default:
            local_8 = 1;
            local_5 = 0;
        }
        switch (local_5) {
        case 0:
            local_3 = local_8;
            local_9 = 0;
            break;
        default:
            local_3 = 0;
            local_9 = 1;
        }
        local_2 = local_1;
        local_1 = local_4;
    } while (local_9);
    switch (local_3) {
    case 1:
        local_10 = 0;
        break;
    default:
        local_10 = (uint64_t)((uint32_t *)frame_28)[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_2 + 1) & 0x3)];
    }
    return local_10;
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

    local_1 = vm_run((uint64_t)code_gcd, param_1, param_2);
    return local_1;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint64_t virt_steps(uint32_t param_1)
{
    uint64_t local_1;

    local_1 = vm_run((uint64_t)code_steps, param_1, 0);
    return local_1;
}

uint32_t plain_triple(uint32_t param_1)
{
    uint32_t local_1;
    uint32_t local_2;

    local_1 = 0;
    for (local_2 = 3; local_2 != 0; local_2--) {
        local_1 += param_1;
    }
    return local_1;
}

uint64_t virt_triple(uint32_t param_1)
{
    uint64_t local_1;

    local_1 = vm_run((uint64_t)code_triple, param_1, 0);
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint32_t local_9;

    if (param_1 <= 1) {
        local_1 = 48;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)param_2 + 8));
        local_1 = local_2;
    }
    local_3 = param_1 * 36;
    local_4 = virt_triple(local_1);
    local_5 = plain_triple(local_1);
    local_6 = virt_steps(local_1);
    local_7 = plain_steps(local_1);
    local_8 = virt_gcd(local_1, local_3);
    local_9 = plain_gcd(local_1, local_3);
    printf("%u %u %u %u %u %u\n", (uint64_t)local_9, (uint64_t)(uint32_t)local_8, (uint64_t)local_7, (uint64_t)(uint32_t)local_6, (uint64_t)local_5, (uint32_t)local_4);
    return 0;
}

void _fini(void)
{
    return;
}
