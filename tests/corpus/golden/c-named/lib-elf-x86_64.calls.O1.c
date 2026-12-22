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

    local_1 = ((uint64_t (*)(void))DAT_00103fa8)();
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

uint64_t FUN_00101060(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101070(void)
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

/* Gives the length of the word hello. */
uint64_t length(void)
{
    uint64_t local_1;

    local_1 = strlen("hello");
    return local_1;
}

/* Adds the lowest and the highest byte of x. */
uint32_t copied(uint32_t x)
{
    return (uint32_t)(uint8_t)x + (x >> 24);
}

/* Stores 1 and 2 in two new blocks and adds them. */
uint64_t fresh(void)
{
    uint64_t local_1;
    uint64_t local_2;

    local_1 = (uint64_t)malloc(4);
    local_2 = (uint64_t)malloc(4);
    *(uint32_t *)local_1 = 1;
    *(uint32_t *)local_2 = 2;
    free((void *)local_1);
    free((void *)local_2);
    return 3;
}

/* Gives x back, and ends the program when x is 7. */
uint64_t stops(uint32_t x)
{
    uint64_t local_1;

    if (x == 7) {
        exit(1);
    } else {
        local_1 = (uint64_t)x;
    }
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;

    local_1 = stops(param_1);
    local_2 = fresh();
    local_3 = copied(param_1);
    local_4 = length();
    __printf_chk(2, "%d %d %d %d\n", (uint64_t)(uint32_t)local_4, (uint64_t)local_3, (uint64_t)(uint32_t)local_2, (uint64_t)(uint32_t)local_1);
    return *(uint64_t *)param_2 == 0;
}

void _fini(void)
{
    return;
}
