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

    local_1 = ((uint64_t (*)(void))DAT_00103fc0)();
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
    return 0x104010;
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

unsigned __int128 mul128(uint64_t param_1, uint64_t param_2)
{
    return (unsigned __int128)param_2 * (unsigned __int128)param_1;
}

uint64_t muldiv(uint64_t param_1, uint64_t param_2, uint64_t param_3)
{
    return (unsigned __int128)param_2 * (unsigned __int128)param_1 / (unsigned __int128)param_3;
}

unsigned __int128 add128(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    return ((unsigned __int128)param_4 << 64 | param_3) + ((unsigned __int128)param_2 << 64 | param_1);
}

double average(uint64_t param_1, int32_t param_2)
{
    int32_t local_1;
    double local_2;
    double local_3;

    local_1 = 0;
    local_2 = 0.0;
    while (local_1 < param_2) {
        local_2 = ((double *)param_1)[local_1] + local_2;
        local_1++;
    }
    if (param_2 == 0) {
        local_3 = 0.0;
    } else {
        local_3 = local_2 / (double)param_2;
    }
    return local_3;
}

float scale(float param_1, int32_t param_2)
{
    return 0.5f + (float)param_2 * param_1;
}

uint32_t rotl(uint32_t param_1, uint32_t param_2)
{
    return (param_1 >> ((uint8_t)-param_2 & 0x1f)) | (param_1 << ((uint8_t)param_2 & 0x1f));
}

uint32_t popcount(uint64_t param_1)
{
    uint64_t local_1;
    uint32_t local_2;

    local_1 = param_1;
    local_2 = 0;
    while (local_1 != 0) {
        local_1 &= (local_1 - 1);
        local_2++;
    }
    return local_2;
}

uint32_t hash(uint64_t param_1)
{
    uint64_t local_1;
    uint32_t local_2;

    local_1 = param_1;
    local_2 = 0x811c9dc5;
    while (*(uint8_t *)local_1 != 0) {
        local_2 = (local_2 ^ ((uint32_t)*(uint8_t *)local_1)) * 0x1000193;
        local_1++;
    }
    return local_2;
}

int main(int param_1, char **param_2)
{
    uint8_t frame_58[40];
    unsigned __int128 local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    float local_5;
    double local_6;
    uint64_t local_7;
    unsigned __int128 local_8;

    *(uint64_t *)frame_58 = 0x3ff8000000000000;
    ((uint64_t *)frame_58)[1] = 0x4004000000000000;
    ((uint64_t *)frame_58)[2] = 0x400c000000000000;
    ((uint64_t *)frame_58)[3] = 0x4012000000000000;
    local_1 = mul128(0x123456789abcdef, (uint64_t)param_1 + 0xffff);
    local_2 = hash(*(uint64_t *)param_2);
    local_3 = popcount((uint64_t)local_1);
    local_4 = rotl(0xdeadbeef, param_1);
    local_5 = scale(1.25f, param_1);
    local_6 = average((uint64_t)frame_58, 4);
    local_7 = muldiv(0x3b9aca07, (uint64_t)param_1, 3);
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(local_1 >> 64), local_7, local_6, (double)local_5, (uint64_t)local_4, (uint64_t)local_3, (uint64_t)local_2);
    local_8 = add128((uint64_t)param_1, (uint64_t)((unsigned __int128)param_1 >> 64), 0xffffffffffffffff, 0xffffffffffffffff);
    return (uint64_t)local_8;
}

uint64_t __udivti3(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    uint32_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint8_t local_4;
    uint64_t local_5;
    uint8_t local_6;
    uint8_t local_7;
    uint8_t local_8;
    uint64_t local_9;
    unsigned __int128 local_10;
    uint32_t local_11;
    uint32_t local_12;
    uint64_t local_13;
    uint32_t local_14;
    uint32_t local_15;
    uint64_t local_16;
    uint64_t local_17;
    uint64_t local_18;

    if (param_4 != 0) {
        if (param_4 <= param_2) {
            if (param_4 == 0) {
                local_1 = 63;
            } else {
                local_2 = 63;
                do {
                    local_4 = param_4 >> local_2 != 0;
                    if (!local_4) {
                        local_5 = local_2 - 1;
                    }
                    local_3 = (uint32_t)local_2;
                    local_2 = local_5;
                } while (!local_4);
                local_1 = local_3;
            }
            if (local_1 != 63) {
                local_6 = (uint8_t)local_1 ^ 0x3f;
                local_7 = local_6 & 0x3f;
                local_8 = (uint8_t)(64 - local_6) & 0x3f;
                local_9 = param_3 << local_7;
                local_10 = ((unsigned __int128)(param_2 >> local_8) << 64) | ((unsigned __int128)((param_1 >> local_8) | (param_2 << local_7)));
                if ((uint64_t)(local_10 % (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7))) < (uint64_t)(((unsigned __int128)(uint64_t)(local_10 / (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7))) * (unsigned __int128)local_9) >> 64)) {
                    local_11 = 0;
                } else {
                    if ((uint64_t)(local_10 / (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7))) * local_9 <= param_1 << local_7) {
                        local_12 = 0;
                    } else {
                        if ((uint64_t)(local_10 % (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7))) == (uint64_t)(((unsigned __int128)(uint64_t)(local_10 / (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7))) * (unsigned __int128)local_9) >> 64)) {
                            local_12 = 1;
                        } else {
                            local_12 = 0;
                        }
                    }
                    switch (local_12) {
                    case 0:
                        local_11 = 1;
                        break;
                    default:
                        local_11 = 0;
                    }
                }
                switch (local_11) {
                case 0:
                    local_13 = (uint64_t)(local_10 / (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7))) - 1;
                    break;
                default:
                    local_13 = local_10 / (unsigned __int128)((param_3 >> local_8) | (param_4 << local_7));
                }
                local_14 = 0;
            } else {
                if (param_4 < param_2) {
                    local_15 = 0;
                } else {
                    if (param_1 < param_3) {
                        local_15 = 1;
                    } else {
                        local_15 = 0;
                    }
                }
                switch (local_15) {
                case 0:
                    local_13 = 1;
                    local_14 = 0;
                    break;
                default:
                    local_14 = 1;
                }
            }
        } else {
            local_13 = 0;
            local_14 = 0;
        }
        local_16 = 0;
    } else {
        if (param_3 <= param_2) {
            if (param_3 != 0) {
                local_17 = param_3;
            } else {
                local_17 = 1 / (unsigned __int128)param_3;
            }
            local_13 = (((unsigned __int128)(param_2 % local_17) << 64) | ((unsigned __int128)param_1)) / (unsigned __int128)local_17;
            local_14 = 0;
        } else {
            local_16 = (((unsigned __int128)param_2 << 64) | ((unsigned __int128)param_1)) / (unsigned __int128)param_3;
            local_14 = 1;
        }
    }
    switch (local_14) {
    case 0:
        local_18 = local_13;
        break;
    default:
        local_18 = local_16;
    }
    return local_18;
}

void _fini(void)
{
    return;
}
