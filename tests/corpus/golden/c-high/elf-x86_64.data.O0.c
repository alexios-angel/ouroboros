uint64_t _init(void)
{
    uint64_t local_1 = DAT_00103fe8;
    if (local_1 == 0) return local_1;
    return __gmon_start__();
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

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_2->field_4 * param_1->field_4 + param_1->field_0 * param_2->field_0;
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
        uint8_t *local_4 = (uint8_t *)(local_2 + param_1);
        uint8_t local_5 = *local_4;
        uint8_t *local_6 = (uint8_t *)(param_1 + (local_1 - local_2 - 1));
        *local_4 = *local_6;
        *local_6 = local_5;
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
    uint64_t frame_28[3];

    frame_28[0] = add;
    frame_28[1] = sub;
    frame_28[2] = mul;
    counter++;
    uint64_t local_1 = frame_28[(int64_t)(int32_t)(uint32_t)(param_1 % 3)];
    return (*(code *)local_1)((uint64_t)param_2, (uint64_t)param_3, (uint64_t)param_3, local_1);
}

uint32_t max_of(uint32_t *param_1, int32_t param_2)
{
    int32_t local_1 = *param_1;
    for (int32_t local_2 = 1; local_2 < param_2; local_2++) {
        if ((int32_t)param_1[local_2] > local_1) {
            local_1 = param_1[local_2];
        }
    }
    return local_1;
}

int main(uint32_t argc, char **argv)
{
    uint64_t frame_58[5];
    uint32_t frame_78[8];

    frame_58[0] = 0x6f726f626f72756f;
    frame_58[1] = 115;
    frame_58[2] = 0;
    frame_58[3] = 0;
    frame_78[0] = 3;
    frame_78[1] = 9;
    frame_78[2] = 2;
    frame_78[3] = 7;
    frame_78[4] = 11;
    frame_78[5] = 4;
    reverse(frame_58);
    uint32_t local_1 = counter;
    uint32_t local_2 = max_of(frame_78, 6);
    uint32_t local_3 = apply(argc, 6, 7);
    uint64_t local_4 = total_name_length(&points, 4);
    printf("%s %d %zu %d %d %d\n", frame_58, dot(&points, ((int64_t)(int32_t)(argc & 0x3) << 4) + 0x104020), local_4, local_3, local_2, local_1);
    return 0;
}

void _fini(void)
{
}
