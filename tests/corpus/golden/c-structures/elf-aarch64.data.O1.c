uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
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
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    bool local_6;

    if (param_2 < 1) {
        local_1 = 0;
    } else {
        local_2 = 0;
        local_3 = (uint64_t)(uint32_t)param_2;
        local_4 = param_1 + 8;
        do {
            local_5 = strlen((char *)*(uint64_t *)local_4);
            local_6 = local_3 != 1;
            local_2 = local_5 + local_2;
            local_3--;
            local_4 += 16;
        } while (local_6);
        local_1 = local_2;
    }
    return local_1;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint8_t local_6;
    bool local_7;

    local_1 = strlen((char *)param_1);
    local_2 = local_1 >> 1;
    if (local_2 != 0) {
        local_3 = local_2;
        local_4 = local_1 + param_1 - 1;
        local_5 = param_1;
        do {
            local_6 = *(uint8_t *)local_5;
            *(uint8_t *)local_5 = *(uint8_t *)local_4;
            *(uint8_t *)local_4 = local_6;
            local_7 = local_3 != 1;
            local_3--;
            local_4--;
            local_5++;
        } while (local_7);
    }
    return local_1;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint64_t param_3)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = (uint64_t)param_1 * 0x55555556;
    local_2 = ((uint64_t *)0x1020a20)[(uint64_t)(int32_t)(param_1 - (uint32_t)((local_1 >> 32) + (local_1 >> 63)) * 3)];
    counter = counter + 1;
    local_3 = ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))local_2)((uint64_t)param_2, (uint64_t)(uint32_t)param_3, param_3, local_2);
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
    return param_2 * param_1;
}

uint32_t max_of(uint64_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    unsigned __int128 local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    unsigned __int128 local_8;
    unsigned __int128 local_9;
    unsigned __int128 local_10;
    uint64_t local_11;
    uint64_t local_12;
    unsigned __int128 local_13;
    unsigned __int128 local_14;
    unsigned __int128 local_15;
    uint32_t local_16;
    uint32_t local_17;
    uint32_t local_18;
    uint32_t local_19;
    uint64_t local_20;
    int32_t local_21;
    uint64_t local_22;
    uint64_t local_23;
    uint64_t local_24;
    int32_t local_25;
    uint32_t local_26;
    uint64_t local_27;

    local_1 = *(uint32_t *)param_1;
    if ((int32_t)param_2 < 2) {
        local_2 = local_1;
    } else {
        if (9 <= param_2) {
            local_3 = (unsigned __int128)local_1 << 96 | ((uint96_t)local_1 << 64 | ((uint64_t)local_1 << 32 | local_1));
            local_4 = (uint64_t)param_2 - 1;
            local_5 = local_4 & 0xfffffffffffffff8;
            local_6 = param_1 + 20;
            local_7 = local_5;
            local_8 = local_3;
            local_9 = local_3;
            while (1) {
                local_10 = *(unsigned __int128 *)local_6;
                local_11 = local_7 - 8;
                local_12 = local_6 + 32;
                local_13 = NEON_smax(*(unsigned __int128 *)(local_6 - 16), local_8, 4);
                local_14 = NEON_smax(local_10, local_9, 4);
                if (local_7 == 8) break;
                local_6 = local_12;
                local_7 = local_11;
                local_8 = local_13;
                local_9 = local_14;
            }
            local_15 = NEON_smax(local_13, local_14, 4);
            local_16 = NEON_smaxv(local_15, 4);
            if (local_4 == local_5) {
                local_17 = 0;
            } else {
                local_17 = 1;
            }
            local_18 = local_16;
            local_19 = local_16;
            local_20 = local_5 | 0x1;
        } else {
            local_19 = local_1;
            local_20 = 1;
            local_17 = 1;
        }
        switch (local_17) {
        case 0:
            local_2 = local_18;
            break;
        default:
            local_21 = local_19;
            local_22 = (uint64_t)param_2 - local_20;
            local_23 = param_1 + (local_20 << 2);
            while (1) {
                local_24 = local_23 + 4;
                local_25 = *(uint32_t *)local_23;
                if (local_21 < local_25) {
                    local_26 = local_25;
                } else {
                    local_26 = local_21;
                }
                local_27 = local_22 - 1;
                if (local_22 == 1) break;
                local_21 = local_26;
                local_22 = local_27;
                local_23 = local_24;
            }
            local_2 = local_26;
        }
    }
    return local_2;
}

int main(int param_1)
{
    uint8_t frame_50[32];
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint8_t local_6;
    bool local_7;
    uint64_t local_8;
    uint64_t local_9;
    uint32_t local_10;
    uint32_t local_11;
    uint64_t local_12;

    *(unsigned __int128 *)frame_50 = ((unsigned __int128)115 << 64 | 0x6f726f626f72756f);
    ((unsigned __int128 *)frame_50)[1] = 0;
    local_1 = strlen((char *)frame_50);
    local_2 = local_1 >> 1;
    if (local_2 != 0) {
        local_3 = local_2;
        local_4 = local_1 + (uint64_t)frame_50 - 1;
        local_5 = (uint64_t)frame_50;
        do {
            local_6 = *(uint8_t *)local_5;
            *(uint8_t *)local_5 = *(uint8_t *)local_4;
            *(uint8_t *)local_4 = local_6;
            local_7 = local_3 != 1;
            local_3--;
            local_4--;
            local_5++;
        } while (local_7);
    }
    local_8 = (uint64_t)param_1 * 0x55555556;
    local_9 = (uint64_t)(param_1 & 0x3) << 4;
    local_10 = *(uint32_t *)(local_9 + 0x1020a38);
    local_11 = *(uint32_t *)(local_9 + 0x1020a3c);
    counter = counter + 1;
    local_12 = ((uint64_t (*)(uint64_t, uint64_t))((uint64_t *)0x1020a20)[(uint64_t)(int32_t)(param_1 - (uint32_t)((local_8 >> 32) + (local_8 >> 63)) * 3)])(6, 7);
    printf("%s %d %zu %d %d %d\n", frame_50, (uint64_t)(local_10 + (local_11 << 1)), 10, (uint64_t)(uint32_t)local_12, 11, (uint64_t)counter);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

void FUN_010109c0(uint64_t param_1)
{
    return;
}

uint64_t FUN_010109c4(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_01020bc0)();
    return local_1;
}
