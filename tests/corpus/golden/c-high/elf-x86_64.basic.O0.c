/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

uint32_t gcd(uint32_t param_1, uint32_t param_2)
{
    while (param_2 != 0) {
        uint32_t local_1 = param_1 % param_2;
        param_1 = param_2;
        param_2 = local_1;
    }
    return param_1;
}

uint64_t fib(int32_t param_1)
{
    if (param_1 <= 1) return (int64_t)param_1;
    uint64_t local_1 = fib(param_1 - 1);
    return fib(param_1 - 2) + local_1;
}

uint64_t classify(uint32_t param_1)
{
    switch (param_1) {
    case 0:
        return 10;
    case 1:
        return 21;
    case 2:
        return 32;
    case 3:
        return 43;
    case 4:
        return 54;
    case 5:
        return 65;
    case 7:
        return 87;
    default:
        return 0xffffffff;
    }
}

uint32_t sum_to(int32_t param_1)
{
    uint32_t local_1 = 0;
    for (int32_t local_2 = 1; local_2 <= param_1; local_2++) {
        local_1 += local_2;
    }
    return local_1;
}

uint32_t collatz(uint64_t param_1)
{
    uint32_t local_1 = 0;
    while (param_1 != 1) {
        param_1 = (uint64_t)((uint32_t)param_1 & 0x1) == 0 ? param_1 >> 1 : param_1 * 3 + 1;
        local_1++;
    }
    return local_1;
}

int main(int argc, char **argv)
{
    int32_t local_1;

    if (argc <= 1) {
        local_1 = 10;
    } else {
        local_1 = (uint32_t)atoi(argv[1]);
    }
    uint32_t local_2 = collatz((int64_t)(int32_t)(local_1 + 1));
    uint32_t local_3 = sum_to(local_1);
    uint32_t local_4 = (uint32_t)(local_1 >> 31) >> 29;
    uint32_t local_5 = classify(((local_1 + local_4) & 0x7) - local_4);
    uint64_t local_6 = fib(local_1);
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", gcd(local_1 * 12, 18), local_6, local_5, local_3, local_2);
    return 0;
}
