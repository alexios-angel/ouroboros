/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

int main(int argc)
{
    uint8_t frame_68[40];
    uint8_t frame_88[32];

    *(uint128_t *)frame_68 = ((uint128_t)0x73 << 64 | 0x6f726f626f72756f);
    *(uint128_t *)((uint64_t)frame_68 + 16) = 0;
    *(uint64_t *)((uint64_t)frame_88 + 16) = 0x40000000b;
    *(uint128_t *)frame_88 = ((uint128_t)0x700000002 << 64 | 0x900000003);
    reverse((uint64_t)frame_68);
    uint32_t local_1 = counter;
    uint32_t local_2 = apply(argc, 6, 7);
    uint64_t local_3 = (uint64_t)(argc & 0x3) << 4;
    uint64_t local_4 = total_name_length((uint64_t *)points, 4);
    printf("%s %d %zu %d %d %d\n", frame_68, *(uint32_t *)(local_3 + 0x104020) * *(uint32_t *)points + ((uint32_t *)points)[1] * *(uint32_t *)(local_3 + 0x104024), local_4, local_2, max_of(frame_88, 6), local_1);
    return 0;
}

uint32_t add(uint64_t param_1, uint64_t param_2)
{
    return param_1 + param_2;
}

uint32_t sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mul(uint32_t param_1, uint32_t param_2)
{
    return param_1 * param_2;
}

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_1->field_0 * param_2->field_0 + param_1->field_4 * param_2->field_4;
}

uint64_t total_name_length(uint64_t *param_1, int32_t param_2)
{
    if (param_2 <= 0) return 0;
    uint64_t *local_1 = param_1;
    uint64_t local_2 = 0;
    while (1) {
        uint64_t *local_3 = local_1 + 2;
        local_2 += strlen((const char *)local_1[1]);
        if (local_3 == param_1 + (uint64_t)((int64_t)param_2 << 1)) break;
        local_1 = local_3;
    }
    return local_2;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1 = strlen((const char *)param_1);
    uint64_t local_2 = local_1 >> 1;
    if (local_2 == 0) return local_1;
    uint64_t local_3 = param_1 - 1 + local_1;
    uint64_t local_4 = param_1;
    uint64_t local_6;
    do {
        uint8_t local_5 = *(uint8_t *)local_4;
        local_6 = local_4 + 1;
        *(uint8_t *)local_4 = *(uint8_t *)local_3;
        *(uint8_t *)local_3 = local_5;
        local_3--;
        local_4 = local_6;
    } while (local_6 != local_2 + param_1);
    return local_3;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint8_t frame_28[24];

    counter++;
    *(uint64_t *)((uint64_t)frame_28 + 16) = (uint64_t)mul;
    *(uint128_t *)frame_28 = ((uint128_t)0x1012d0 << 64 | 0x1012c0);
    uint32_t local_1 = param_1 / 3;
    return ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))((uint64_t *)frame_28)[param_1 % 3])((uint64_t)param_2, (uint64_t)param_3, (uint64_t)(local_1 + local_1 * 2), (uint64_t)(uint32_t)(param_1 >> 31));
}

uint64_t max_of(uint32_t *param_1, int32_t param_2)
{
    int32_t local_1 = *param_1;
    uint64_t local_2;
    bool local_3;
    uint64_t local_9;
    if (param_2 <= 1) {
        local_2 = (uint32_t)local_1;
        local_3 = false;
    } else {
        uint32_t *local_4 = param_1 + 2;
        uint32_t *local_5 = local_4 + (uint64_t)(uint32_t)(param_2 - 2);
        uint32_t local_6;
        bool local_7;
        if (((param_2 * 4 - 4) & 0x4) == 0) {
            local_6 = local_1;
            local_4 = param_1 + 1;
            local_7 = false;
        } else {
            int32_t local_8 = param_1[1];
            local_9 = local_8 <= local_1 ? (uint64_t)(uint32_t)local_1 : (uint64_t)(uint32_t)local_8;
            if (local_4 == local_5) {
                local_7 = true;
            } else {
                local_6 = local_9;
                local_7 = false;
            }
        }
        if (local_7) {
            local_3 = true;
        } else {
            int32_t local_10 = local_6;
            while (1) {
                int32_t local_11 = *local_4;
                int32_t local_12 = local_11 <= local_10 ? local_10 : local_11;
                int32_t local_13 = local_4[1];
                local_2 = local_13 <= local_12 ? (uint64_t)(uint32_t)local_12 : (uint64_t)(uint32_t)local_13;
                local_4 += 2;
                uint32_t local_14 = local_2;
                if (local_4 == local_5) break;
                local_10 = local_14;
            }
            local_3 = false;
        }
    }
    return local_3 ? local_9 : local_2;
}
