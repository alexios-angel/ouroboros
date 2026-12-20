/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

uint32_t mba_add(uint32_t param_1, uint32_t param_2)
{
    return param_1 + param_2;
}

uint32_t mba_sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mba_xor(uint32_t param_1, uint32_t param_2)
{
    return param_1 ^ param_2;
}

uint32_t mba_or(uint32_t param_1, uint32_t param_2)
{
    return param_1 | param_2;
}

uint64_t mba_long(uint64_t param_1, uint64_t param_2)
{
    return (param_1 & param_2) * 4;
}

uint32_t mba_three(uint32_t param_1, uint32_t param_2, uint32_t param_3)
{
    return param_3 + (param_1 + param_2);
}

uint64_t opaque_even(uint64_t param_1)
{
    return 1;
}

uint64_t opaque_square(uint64_t param_1)
{
    return 5;
}

int main(int argc, char **argv)
{
    uint32_t local_1;

    if (argc <= 1) {
        local_1 = 7;
    } else {
        local_1 = atoi(argv[1]);
    }
    uint32_t local_2 = argc * 3;
    uint32_t local_3 = opaque_square((uint64_t)local_2);
    uint32_t local_4 = opaque_even((uint64_t)local_1);
    uint32_t local_5 = mba_three(local_1, local_2, 5);
    uint64_t local_6 = mba_long((uint64_t)local_1, (uint64_t)local_2);
    uint32_t local_7 = mba_or(local_1, local_2);
    uint32_t local_8 = mba_xor(local_1, local_2);
    uint32_t local_9 = mba_sub(local_1, local_2);
    printf("%u %u %u %u %lu %u %d %d\n", mba_add(local_1, local_2), local_9, local_8, local_7, local_6, local_5, local_4, local_3);
    return 0;
}
