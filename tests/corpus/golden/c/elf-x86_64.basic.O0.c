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
            __cxa_finalize(__dso_handle);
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

uint32_t gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;

    local_1 = param_2;
    local_2 = param_1;
    while (local_1 != 0) {
        local_3 = local_2 % local_1;
        local_2 = local_1;
        local_1 = local_3;
    }
    return local_2;
}

uint64_t fib(int32_t param_1)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    if (1 < param_1) {
        local_1 = fib(param_1 - 1);
        local_2 = fib(param_1 - 2);
        local_3 = local_2 + local_1;
    } else {
        local_3 = (uint64_t)param_1;
    }
    return local_3;
}

uint64_t classify(uint32_t param_1)
{
    uint64_t local_1;

    switch (param_1) {
    case 0:
        local_1 = 10;
        break;
    case 1:
        local_1 = 21;
        break;
    case 2:
        local_1 = 32;
        break;
    case 3:
        local_1 = 43;
        break;
    case 4:
        local_1 = 54;
        break;
    case 5:
        local_1 = 65;
        break;
    case 7:
        local_1 = 87;
        break;
    default:
        local_1 = 0xffffffff;
    }
    return local_1;
}

uint32_t sum_to(int32_t param_1)
{
    uint32_t local_1;
    int32_t local_2;

    local_1 = 0;
    for (local_2 = 1; local_2 <= param_1; local_2++) {
        local_1 += local_2;
    }
    return local_1;
}

uint32_t collatz(uint64_t param_1)
{
    uint64_t local_1;
    uint32_t local_2;

    local_1 = param_1;
    local_2 = 0;
    while (local_1 != 1) {
        if ((uint64_t)((uint32_t)local_1 & 0x1) == 0) {
            local_1 >>= 1;
        } else {
            local_1 = local_1 * 3 + 1;
        }
        local_2++;
    }
    return local_2;
}

int main(int param_1, char **param_2)
{
    int32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint64_t local_7;
    uint32_t local_8;

    if (param_1 <= 1) {
        local_1 = 10;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)param_2 + 8));
        local_1 = local_2;
    }
    local_3 = collatz((uint64_t)(int32_t)(local_1 + 1));
    local_4 = sum_to(local_1);
    local_5 = (uint32_t)(local_1 >> 31) >> 29;
    local_6 = classify(((local_1 + local_5) & 0x7) - local_5);
    local_7 = fib(local_1);
    local_8 = gcd(local_1 * 12, 18);
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", (uint64_t)local_8, local_7, (uint64_t)(uint32_t)local_6, (uint64_t)local_4, (uint64_t)local_3);
    return 0;
}

void _fini(void)
{
    return;
}
