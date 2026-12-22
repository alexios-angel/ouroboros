uint32_t crc32(uint64_t param_1, uint64_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;

    if (param_2 == 0) {
        local_1 = 0xffffffff;
    } else {
        local_2 = 0xffffffff;
        local_3 = param_1;
        do {
            local_4 = local_3 + 1;
            local_2 = (local_2 >> 8) ^ ((uint32_t *)DAT_00102120)[(uint8_t)local_2 ^ (*(uint8_t *)local_3)];
            local_3 = local_4;
        } while (local_4 != param_1 + param_2);
        local_1 = local_2;
    }
    return ~local_1;
}
