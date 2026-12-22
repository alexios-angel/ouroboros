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

int main(int argc)
{
    uint8_t frame_68[40];
    uint8_t frame_88[32];
    int32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    int32_t local_5;
    uint32_t local_6;
    int32_t local_7;
    int32_t local_8;
    uint64_t local_9;
    int32_t local_10;
    uint32_t local_11;
    uint64_t local_12;
    uint64_t local_13;
    uint64_t local_14;

    *(uint64_t *)frame_68 = 0x6f726f626f72756f;
    ((uint64_t *)frame_68)[1] = 115;
    ((uint64_t *)frame_68)[2] = 0;
    ((uint64_t *)frame_68)[3] = 0;
    ((uint64_t *)frame_88)[2] = 0x40000000b;
    *(uint64_t *)frame_88 = 0x900000003;
    ((uint64_t *)frame_88)[1] = 0x700000002;
    reverse((uint64_t)frame_68);
    local_1 = ((uint32_t *)frame_88)[1];
    local_2 = counter;
    if (local_1 <= 3) {
        local_3 = 3;
    } else {
        local_3 = local_1;
    }
    local_4 = (uint64_t)frame_88 + 4;
    local_5 = local_3;
    do {
        local_7 = *(uint32_t *)(local_4 + 4);
        if (local_7 <= local_5) {
            local_8 = local_5;
        } else {
            local_8 = local_7;
        }
        local_9 = local_4 + 8;
        local_10 = *(uint32_t *)(local_4 + 8);
        if (local_10 <= local_8) {
            local_11 = local_8;
        } else {
            local_11 = local_10;
        }
        local_4 = local_9;
        local_5 = local_11;
        local_6 = local_11;
    } while ((uint64_t)frame_88 + 20 != local_9);
    local_12 = apply(argc, 6, 7);
    local_13 = (uint64_t)(argc & 0x3) << 4;
    local_14 = total_name_length((uint64_t)points, 4);
    __printf_chk(2, "%s %d %zu %d %d %d\n", frame_68, (uint64_t)(*(uint32_t *)(local_13 + (uint64_t)points) * *(uint32_t *)points + ((uint32_t *)points)[1] * *(uint32_t *)(local_13 + ((uint64_t)points + 4))), local_14, (uint64_t)(uint32_t)local_12, local_6, local_2);
    return 0;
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

uint32_t add(uint64_t a, uint64_t b)
{
    return a + b;
}

uint32_t sub(uint32_t a, uint32_t b)
{
    return a - b;
}

uint32_t mul(uint32_t a, uint32_t b)
{
    return a * b;
}

/* Dot product of two points. */
uint32_t dot(uint64_t p, uint64_t q)
{
    return *(uint32_t *)p * *(uint32_t *)q + *(uint32_t *)(p + 4) * *(uint32_t *)(q + 4);
}

/* Adds up the lengths of the names in an array of records. */
uint64_t total_name_length(uint64_t items, int32_t count)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint64_t local_6;

    if (count <= 0) {
        local_1 = 0;
    } else {
        local_2 = items;
        local_3 = 0;
        while (1) {
            local_4 = local_2 + 16;
            local_5 = strlen((char *)*(uint64_t *)(local_2 + 8));
            local_6 = local_3 + local_5;
            if (local_4 == items + ((uint64_t)count << 4)) break;
            local_2 = local_4;
            local_3 = local_6;
        }
        local_1 = local_6;
    }
    return local_1;
}

/* Reverses a string in place. */
uint64_t reverse(uint64_t text)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint8_t local_6;
    uint64_t local_7;

    local_1 = strlen((char *)text);
    local_2 = local_1 >> 1;
    if (local_2 == 0) {
        local_3 = local_1;
    } else {
        local_4 = text - 1 + local_1;
        local_5 = text;
        do {
            local_6 = *(uint8_t *)local_5;
            local_7 = local_5 + 1;
            *(uint8_t *)local_5 = *(uint8_t *)local_4;
            *(uint8_t *)local_4 = local_6;
            local_4--;
            local_5 = local_7;
        } while (local_7 != local_2 + text);
        local_3 = local_4;
    }
    return local_3;
}

/* Calls one of three operations picked from a table of function pointers. */
uint64_t apply(int32_t which, uint32_t a, uint32_t b)
{
    uint8_t frame_28[24];
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;

    counter = counter + 1;
    ((uint64_t *)frame_28)[2] = (uint64_t)mul;
    *(uint64_t *)frame_28 = (uint64_t)add;
    ((uint64_t *)frame_28)[1] = (uint64_t)sub;
    local_1 = which >> 31;
    local_2 = (uint32_t)(((uint64_t)which * 0x55555556) >> 32) - local_1;
    local_3 = local_2 + local_2 * 2;
    local_4 = ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))((uint64_t *)frame_28)[(uint64_t)(int32_t)(which - local_3)])((uint64_t)a, (uint64_t)b, (uint64_t)local_3, (uint64_t)local_1);
    return local_4;
}

/* The largest of count integers. */
uint64_t max_of(uint64_t values, int32_t count)
{
    int32_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    int32_t local_9;
    uint64_t local_10;
    uint64_t local_11;
    int32_t local_12;
    uint64_t local_13;
    int32_t local_14;
    int32_t local_15;
    int32_t local_16;
    uint64_t local_17;
    uint64_t local_18;
    uint32_t local_19;
    uint64_t local_20;

    local_1 = *(uint32_t *)values;
    if (count <= 1) {
        local_2 = (uint64_t)(uint32_t)local_1;
        local_3 = 0;
    } else {
        local_4 = values + 8;
        local_5 = local_4 + (uint64_t)(count - 2) * 4;
        if (((count * 4 - 4) & 0x4) == 0) {
            local_6 = local_1;
            local_7 = values + 4;
            local_8 = 0;
        } else {
            local_9 = *(uint32_t *)(values + 4);
            if (local_9 <= local_1) {
                local_10 = (uint64_t)(uint32_t)local_1;
            } else {
                local_10 = (uint64_t)(uint32_t)local_9;
            }
            if (local_4 == local_5) {
                local_8 = 1;
            } else {
                local_6 = (uint32_t)local_10;
                local_8 = 0;
            }
            local_7 = local_4;
            local_11 = local_10;
        }
        switch (local_8) {
        case 0:
            local_12 = local_6;
            local_13 = local_7;
            while (1) {
                local_14 = *(uint32_t *)local_13;
                if (local_14 <= local_12) {
                    local_15 = local_12;
                } else {
                    local_15 = local_14;
                }
                local_16 = *(uint32_t *)(local_13 + 4);
                if (local_16 <= local_15) {
                    local_17 = (uint64_t)(uint32_t)local_15;
                } else {
                    local_17 = (uint64_t)(uint32_t)local_16;
                }
                local_18 = local_13 + 8;
                local_19 = (uint32_t)local_17;
                if (local_18 == local_5) break;
                local_12 = local_19;
                local_13 = local_18;
            }
            local_2 = local_17;
            local_3 = 0;
            break;
        default:
            local_3 = 1;
        }
    }
    switch (local_3) {
    case 0:
        local_20 = local_2;
        break;
    default:
        local_20 = local_11;
    }
    return local_20;
}

void _fini(void)
{
    return;
}
