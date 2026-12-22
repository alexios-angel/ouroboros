uint64_t aes(uint64_t param_1, uint64_t param_2)
{
    uint64_t local_1;
    uint64_t in_RAX;
    uint64_t local_2;
    uint64_t local_3;

    if (param_2 == 0) {
        local_1 = in_RAX;
    } else {
        local_2 = param_1;
        do {
            *(uint8_t *)local_2 = *(uint8_t *)((uint64_t)*(uint8_t *)local_2 + (uint64_t)DAT_00102020);
            local_3 = local_2 + 1;
            local_2 = local_3;
        } while (local_3 != param_1 + param_2);
        local_1 = local_2;
    }
    return local_1;
}
