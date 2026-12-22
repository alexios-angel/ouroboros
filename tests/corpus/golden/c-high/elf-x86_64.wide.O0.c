/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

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
    return (((unsigned __int128)param_4 << 64) | param_3) + (((unsigned __int128)param_2 << 64) | param_1);
}

double average(double *param_1, int32_t param_2)
{
    double local_2 = 0.0;
    for (int32_t local_1 = 0; local_1 < param_2; local_1++) {
        local_2 += param_1[local_1];
    }
    return param_2 == 0 ? 0.0 : local_2 / (double)param_2;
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
    uint32_t local_1 = 0;
    while (param_1 != 0) {
        param_1 &= param_1 - 1;
        local_1++;
    }
    return local_1;
}

uint32_t hash(uint8_t *param_1)
{
    uint32_t local_1 = 0x811c9dc5;
    while (*param_1 != 0) {
        local_1 = (local_1 ^ (*param_1)) * 0x1000193;
        param_1++;
    }
    return local_1;
}

int main(int argc, char **argv)
{
    uint64_t frame_58[5];

    frame_58[0] = 0x3ff8000000000000;
    frame_58[1] = 0x4004000000000000;
    frame_58[2] = 0x400c000000000000;
    frame_58[3] = 0x4012000000000000;
    unsigned __int128 local_1 = mul128(0x123456789abcdef, (int64_t)argc + 0xffff);
    printf("%llx %llu %f %f %x %d %x\n", (uint64_t)(local_1 >> 64), muldiv(1000000007, (int64_t)argc, 3), average(frame_58, 4), (double)scale(1.25f, argc), (uint64_t)rotl(0xdeadbeef, argc), (uint64_t)popcount((uint64_t)local_1), (uint64_t)hash(*argv));
    return add128((int64_t)argc, (uint64_t)((__int128)argc >> 64), 0xffffffffffffffff, 0xffffffffffffffff);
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
