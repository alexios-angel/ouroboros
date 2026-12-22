/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, entry, deregister_tm_clones, register_tm_clones, __do_global_dtors_aux,
   frame_dummy, _fini. */

int main(int argc, char **argv)
{
    uint64_t local_1 = (int64_t)argc + 0xffff;
    uint64_t local_2 = local_1 * 0x123456789abcdef;
    uint8_t *local_3 = (uint8_t *)*argv;
    uint8_t local_4 = *local_3;
    uint32_t local_5;
    if (local_4 == 0) {
        local_5 = 0x811c9dc5;
    } else {
        uint32_t local_6 = local_4;
        local_5 = 0x811c9dc5;
        while (1) {
            uint8_t *local_7 = local_3 + 1;
            local_5 = (local_6 ^ local_5) * 0x1000193;
            uint8_t local_8 = local_3[1];
            local_6 = local_8;
            if (local_8 == 0) break;
            local_3 = local_7;
        }
    }
    uint32_t local_9;
    if (local_2 == 0) {
        local_9 = 0;
    } else {
        local_9 = 0;
        do {
            local_9++;
            local_2 &= local_2 - 1;
        } while (local_2 != 0);
    }
    uint8_t local_10 = (uint8_t)argc & 0x1f;
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(((unsigned __int128)local_1 * 0x123456789abcdef) >> 64), (uint64_t)((unsigned __int128)(uint64_t)argc * 1000000007 / 3), 3.0, (double)((float)argc * 1.25f + 0.5f), (uint64_t)((0xdeadbeef << local_10) | (0xdeadbeef >> (32 - local_10))), (uint64_t)local_9, local_5);
    return argc - 1;
}

unsigned __int128 mul128(uint64_t param_1, uint64_t param_2)
{
    return (unsigned __int128)param_1 * (unsigned __int128)param_2;
}

uint64_t muldiv(uint64_t param_1, uint64_t param_2, uint64_t param_3)
{
    return (unsigned __int128)param_2 * (unsigned __int128)param_1 / (unsigned __int128)param_3;
}

unsigned __int128 add128(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    return (((unsigned __int128)param_4 << 64) | param_3) + (((unsigned __int128)param_2 << 64) | param_1);
}

double average(double *param_1, int32_t param_2)
{
    bool local_1;
    double local_2;
    double local_3;

    if (param_2 <= 0) {
        local_1 = param_2 == 0;
        local_2 = 0.0;
        local_3 = 0.0;
    } else {
        double *local_4 = param_1 + (int64_t)param_2;
        double local_5;
        bool local_6;
        if ((param_2 & 0x1) == 0) {
            local_5 = 0.0;
            local_6 = false;
        } else {
            local_5 = 0.0 + *param_1;
            param_1++;
            local_6 = param_1 == local_4;
            local_2 = local_5;
        }
        if (!local_6) {
            while (1) {
                double *local_7 = param_1 + 2;
                local_5 = local_5 + *param_1 + param_1[1];
                if (local_7 == local_4) break;
                param_1 = local_7;
            }
            local_2 = local_5;
        }
        local_1 = false;
    }
    return local_1 ? local_3 : local_2 / (double)param_2;
}

float scale(float param_1, int32_t param_2)
{
    return (float)param_2 * param_1 + 0.5f;
}

uint32_t rotl(uint32_t param_1, uint8_t param_2)
{
    uint8_t local_1 = param_2 & 0x1f;
    return (param_1 << local_1) | (param_1 >> (32 - local_1));
}

uint32_t popcount(uint64_t param_1)
{
    uint32_t local_1 = 0;
    while (param_1 != 0) {
        param_1 &= param_1 - 1;
        local_1++;
    }
    return local_1;
}

uint32_t hash(uint8_t *param_1)
{
    uint8_t local_1 = *param_1;
    if (local_1 == 0) return 0x811c9dc5;
    uint32_t local_2 = 0x811c9dc5;
    uint32_t local_3 = local_1;
    uint8_t local_4;
    do {
        local_4 = param_1[1];
        local_2 = (local_2 ^ local_3) * 0x1000193;
        local_3 = local_4;
        param_1++;
    } while (local_4 != 0);
    return local_2;
}

uint64_t __udivti3(uint64_t param_1, uint64_t param_2, uint64_t param_3, uint64_t param_4)
{
    uint64_t local_11;
    bool local_12;
    uint64_t local_13;

    if (param_4 != 0) {
        if (param_4 <= param_2) {
            uint32_t local_1;
            if (param_4 == 0) {
                local_1 = 63;
            } else {
                uint64_t local_2 = 63;
                bool local_3;
                uint64_t local_4;
                do {
                    local_3 = param_4 >> local_2 != 0;
                    if (!local_3) {
                        local_4 = local_2 - 1;
                    }
                    local_1 = local_2;
                    local_2 = local_4;
                } while (!local_3);
            }
            if (local_1 != 63) {
                uint8_t local_5 = (uint8_t)local_1 ^ 0x3f;
                uint8_t local_6 = local_5 & 0x3f;
                uint8_t local_7 = (64 - local_5) & 0x3f;
                uint64_t local_8 = param_3 << local_6;
                unsigned __int128 local_9 = ((unsigned __int128)(param_2 >> local_7) << 64) | ((unsigned __int128)((param_1 >> local_7) | (param_2 << local_6)));
                uint32_t local_10;
                if ((uint64_t)(local_9 % ((param_3 >> local_7) | (param_4 << local_6))) < (uint64_t)(((unsigned __int128)(uint64_t)(local_9 / ((param_3 >> local_7) | (param_4 << local_6))) * (unsigned __int128)local_8) >> 64)) {
                    local_10 = 0;
                } else {
                    local_10 = (uint64_t)(local_9 / ((param_3 >> local_7) | (param_4 << local_6))) * local_8 > param_1 << local_6 && (uint64_t)(local_9 % ((param_3 >> local_7) | (param_4 << local_6))) == (uint64_t)(((unsigned __int128)(uint64_t)(local_9 / ((param_3 >> local_7) | (param_4 << local_6))) * (unsigned __int128)local_8) >> 64) ? 0 : 1;
                }
                local_11 = local_10 ? (uint64_t)(local_9 / ((param_3 >> local_7) | (param_4 << local_6))) : (uint64_t)(local_9 / ((param_3 >> local_7) | (param_4 << local_6))) - 1;
                local_12 = false;
            } else if (param_4 >= param_2 && param_1 < param_3) {
                local_12 = true;
            } else {
                local_11 = 1;
                local_12 = false;
            }
        } else {
            local_11 = 0;
            local_12 = false;
        }
        local_13 = 0;
    } else if (param_3 <= param_2) {
        uint64_t local_14 = param_3 != 0 ? param_3 : (uint64_t)(1 / (unsigned __int128)param_3);
        local_11 = (((unsigned __int128)(param_2 % local_14) << 64) | ((unsigned __int128)param_1)) / (unsigned __int128)local_14;
        local_12 = false;
    } else {
        local_13 = (((unsigned __int128)param_2 << 64) | ((unsigned __int128)param_1)) / (unsigned __int128)param_3;
        local_12 = true;
    }
    return local_12 ? local_13 : local_11;
}
