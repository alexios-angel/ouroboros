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
            __cxa_finalize(*(uint64_t *)__dso_handle);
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
    int32_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = 0;
    local_2 = 0;
    while (local_1 < param_2) {
        local_3 = strlen((char *)*(uint64_t *)(param_1 + ((uint64_t)local_1 << 4) + 8));
        local_1++;
        local_2 += local_3;
    }
    return local_2;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint64_t local_6;

    local_1 = strlen((char *)param_1);
    local_2 = 0;
    while (1) {
        local_3 = local_1 >> 1;
        if (local_2 >= local_3) break;
        local_4 = local_2 + param_1;
        local_5 = *(uint8_t *)local_4;
        local_6 = param_1 + (local_1 - local_2 - 1);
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
    uint8_t frame_28[24];
    uint32_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    *(uint64_t *)frame_28 = (uint64_t)add;
    ((uint64_t *)frame_28)[1] = (uint64_t)sub;
    ((uint64_t *)frame_28)[2] = (uint64_t)mul;
    counter = counter + 1;
    local_1 = (uint32_t)(((uint64_t)param_1 * 0x55555556) >> 32) - (uint32_t)(param_1 >> 31);
    local_2 = ((uint64_t *)frame_28)[(uint64_t)(int32_t)(param_1 - (local_1 + local_1 + local_1))];
    local_3 = ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))local_2)((uint64_t)param_2, (uint64_t)param_3, (uint64_t)param_3, local_2);
    return local_3;
}

uint32_t max_of(uint64_t param_1, int32_t param_2)
{
    int32_t local_1;
    int32_t local_2;

    local_1 = *(uint32_t *)param_1;
    for (local_2 = 1; local_2 < param_2; local_2++) {
        if ((int32_t)((uint32_t *)param_1)[local_2] > local_1) {
            local_1 = ((uint32_t *)param_1)[local_2];
        }
    }
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint8_t frame_58[40];
    uint8_t frame_78[32];
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint32_t local_5;

    *(uint64_t *)frame_58 = 0x6f726f626f72756f;
    ((uint64_t *)frame_58)[1] = 115;
    ((uint64_t *)frame_58)[2] = 0;
    ((uint64_t *)frame_58)[3] = 0;
    *(uint32_t *)frame_78 = 3;
    ((uint32_t *)frame_78)[1] = 9;
    ((uint32_t *)frame_78)[2] = 2;
    ((uint32_t *)frame_78)[3] = 7;
    ((uint32_t *)frame_78)[4] = 11;
    ((uint32_t *)frame_78)[5] = 4;
    reverse((uint64_t)frame_58);
    local_1 = counter;
    local_2 = max_of((uint64_t)frame_78, 6);
    local_3 = apply(param_1, 6, 7);
    local_4 = total_name_length((uint64_t)points, 4);
    local_5 = dot((struct s_5a9427 *)points, (struct s_5a9427 *)(((uint64_t)(int32_t)(param_1 & 0x3) << 4) + (uint64_t)points));
    printf("%s %d %zu %d %d %d\n", frame_58, (uint64_t)local_5, local_4, (uint64_t)(uint32_t)local_3, (uint64_t)local_2, local_1);
    return 0;
}

void _fini(void)
{
    return;
}
