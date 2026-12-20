uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_2->field_0 * param_1->field_0 + param_2->field_4 * param_1->field_4;
}

uint64_t total_name_length(uint64_t param_1, int32_t param_2)
{
    if (param_2 < 1) return 0;
    uint64_t local_1 = 0;
    uint64_t local_2 = (uint64_t)(uint32_t)param_2;
    uint64_t local_3 = param_1 + 8;
    bool local_5;
    do {
        uint64_t local_4 = strlen(*(uint64_t *)local_3);
        local_5 = local_2 != 1;
        local_1 += local_4;
        local_2--;
        local_3 += 16;
    } while (local_5);
    return local_1;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1 = strlen(param_1);
    uint64_t local_2 = local_1 >> 1;
    if (local_2 != 0) {
        uint64_t local_3 = local_1 + param_1 - 1;
        bool local_5;
        do {
            uint8_t local_4 = *(uint8_t *)param_1;
            *(uint8_t *)param_1 = *(uint8_t *)local_3;
            *(uint8_t *)local_3 = local_4;
            local_5 = local_2 != 1;
            local_2--;
            local_3--;
            param_1++;
        } while (local_5);
    }
    return local_1;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint64_t param_3)
{
    uint64_t local_1 = ((uint64_t *)0x1020a20)[(int64_t)(int32_t)(uint32_t)(param_1 % 3)];
    counter++;
    return (*(code *)local_1)((uint64_t)param_2, (uint64_t)(uint32_t)param_3, param_3, local_1);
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
    return param_2 * param_1;
}

uint32_t max_of(uint64_t param_1, uint32_t param_2)
{
    uint32_t local_1 = *(uint32_t *)param_1;
    if ((int32_t)param_2 < 2) return local_1;
    uint32_t local_11;
    uint32_t local_12;
    uint64_t local_13;
    if (param_2 >= 9) {
        unsigned __int128 local_2 = ((unsigned __int128)local_1 << 96) | (((uint96_t)local_1 << 64) | (((uint64_t)local_1 << 32) | local_1));
        uint64_t local_3 = (uint64_t)param_2 - 1;
        uint64_t local_4 = local_3 & 0xfffffffffffffff8;
        uint64_t local_5 = param_1 + 20;
        uint64_t local_6 = local_4;
        unsigned __int128 local_7 = local_2;
        while (1) {
            unsigned __int128 local_8 = *(unsigned __int128 *)local_5;
            uint64_t local_9 = local_6 - 8;
            uint64_t local_10 = local_5 + 32;
            local_2 = NEON_smax(*(unsigned __int128 *)(local_5 - 16), local_2, 4);
            local_7 = NEON_smax(local_8, local_7, 4);
            if (local_6 == 8) break;
            local_5 = local_10;
            local_6 = local_9;
        }
        local_11 = NEON_smaxv(NEON_smax(local_2, local_7, 4), 4);
        local_12 = local_3 != local_4;
        local_1 = local_11;
        local_13 = local_4 | 0x1;
    } else {
        local_13 = 1;
        local_12 = 1;
    }
    if (!local_12) return local_11;
    int32_t local_14 = local_1;
    uint64_t local_15 = (uint64_t)param_2 - local_13;
    uint64_t local_16 = param_1 + (local_13 << 2);
    uint32_t local_19;
    while (1) {
        uint64_t local_17 = local_16 + 4;
        int32_t local_18 = *(uint32_t *)local_16;
        local_19 = local_14 < local_18 ? local_18 : local_14;
        uint64_t local_20 = local_15 - 1;
        if (local_15 == 1) break;
        local_14 = local_19;
        local_15 = local_20;
        local_16 = local_17;
    }
    return local_19;
}

uint64_t main(int32_t param_1)
{
    uint8_t frame_50[16];
    uint8_t frame_40[16];

    *(unsigned __int128 *)frame_50 = 0x736f726f626f72756f;
    *(unsigned __int128 *)frame_40 = 0;
    uint64_t local_1 = strlen(frame_50);
    uint64_t local_2 = local_1 >> 1;
    if (local_2 != 0) {
        uint64_t local_3 = local_1 + frame_50 - 1;
        uint64_t local_4 = frame_50;
        bool local_6;
        do {
            uint8_t local_5 = *(uint8_t *)local_4;
            *(uint8_t *)local_4 = *(uint8_t *)local_3;
            *(uint8_t *)local_3 = local_5;
            local_6 = local_2 != 1;
            local_2--;
            local_3--;
            local_4++;
        } while (local_6);
    }
    uint64_t local_7 = (uint64_t)(param_1 & 0x3) << 4;
    uint32_t local_8 = *(uint32_t *)(local_7 + 0x1020a38);
    uint32_t local_9 = *(uint32_t *)(local_7 + 0x1020a3c);
    counter++;
    uint64_t local_10 = (*(code *)((uint64_t *)0x1020a20)[(int64_t)(int32_t)(uint32_t)(param_1 % 3)])(6, 7);
    printf("%s %d %zu %d %d %d\n", frame_50, (uint64_t)(local_8 + (local_9 << 1)), 10, (uint64_t)(uint32_t)local_10, 11, (uint64_t)counter);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
}

void FUN_010109c0(uint64_t param_1)
{
}

uint64_t FUN_010109c4(void)
{
    return (*(code *)DAT_01020bc0)();
}
