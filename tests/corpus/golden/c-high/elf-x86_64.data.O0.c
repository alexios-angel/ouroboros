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
    return (*(code *)DAT_00103fb8)();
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
    return 0x104060;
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

uint32_t dot(uint64_t param_1, uint64_t param_2)
{
    return *(uint32_t *)(param_2 + 4) * *(uint32_t *)(param_1 + 4) + *(uint32_t *)param_1 * *(uint32_t *)param_2;
}

uint64_t total_name_length(uint64_t param_1, int32_t param_2)
{
    int32_t local_1 = 0;
    uint64_t local_2 = 0;
    while (local_1 < param_2) {
        uint64_t local_3 = strlen(*(uint64_t *)(param_1 + ((int64_t)local_1 << 4) + 8));
        local_1++;
        local_2 += local_3;
    }
    return local_2;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1 = strlen(param_1);
    uint64_t local_2 = 0;
    uint64_t local_3;
    while (1) {
        local_3 = local_1 >> 1;
        if (local_2 >= local_3) break;
        uint64_t local_4 = local_2 + param_1;
        uint8_t local_5 = *(uint8_t *)local_4;
        uint64_t local_6 = param_1 + (local_1 - local_2 - 1);
        *(uint8_t *)local_4 = *(uint8_t *)local_6;
        *(uint8_t *)local_6 = local_5;
        local_2++;
    }
    return local_3;
}

uint32_t add(uint32_t param_1, uint32_t param_2)
{
    return param_2 + param_1;
}

uint32_t sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mul(uint32_t param_1, uint32_t param_2)
{
    return param_1 * param_2;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint64_t frame_28;

    frame_28 = add;
    uint64_t frame_20 = sub;
    uint64_t frame_18 = mul;
    counter++;
    uint32_t local_1 = (uint32_t)(((int64_t)param_1 * 0x55555556) >> 32) - (uint32_t)(param_1 >> 31);
    uint64_t local_2 = ((uint64_t *)&frame_28)[(int64_t)(int32_t)(param_1 - (local_1 + local_1 + local_1))];
    return (*(code *)local_2)((uint64_t)param_2, (uint64_t)param_3, (uint64_t)param_3, local_2);
}

uint32_t max_of(uint64_t param_1, int32_t param_2)
{
    int32_t local_1 = *(uint32_t *)param_1;
    for (int32_t local_2 = 1; local_2 < param_2; local_2++) {
        if ((int32_t)((uint32_t *)param_1)[local_2] > local_1) {
            local_1 = ((uint32_t *)param_1)[local_2];
        }
    }
    return local_1;
}

uint64_t main(uint32_t param_1, uint64_t param_2)
{
    uint64_t frame_58;
    uint32_t frame_78;

    frame_58 = 0x6f726f626f72756f;
    uint64_t frame_50 = 115;
    uint64_t frame_48 = 0;
    uint64_t frame_40 = 0;
    frame_78 = 3;
    uint32_t frame_74 = 9;
    uint32_t frame_70 = 2;
    uint32_t frame_6c = 7;
    uint32_t frame_68 = 11;
    uint32_t frame_64 = 4;
    reverse(&frame_58);
    uint32_t local_1 = max_of(&frame_78, 6);
    uint64_t local_2 = apply(param_1, 6, 7);
    uint64_t local_3 = total_name_length(&points, 4);
    printf("%s %d %zu %d %d %d\n", &frame_58, (uint64_t)dot(&points, ((int64_t)(int32_t)(param_1 & 0x3) << 4) + 0x104020), local_3, (uint64_t)(uint32_t)local_2, (uint64_t)local_1);
    return 0;
}

void _fini(void)
{
    return;
}
