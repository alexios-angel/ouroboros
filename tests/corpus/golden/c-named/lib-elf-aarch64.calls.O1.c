uint64_t entry(void)
{
    uint64_t local_1;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
    return local_1;
}

uint64_t FUN_01010744(void)
{
    uint64_t local_1;

    local_1 = abort();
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
    uint32_t frame_14;
    uint8_t frame_1c[3];
    uint8_t frame_19;
    uint8_t frame_15;

    frame_14 = x;
    memset(frame_1c, 0, 8);
    memcpy(frame_1c, &frame_14, 4);
    return (uint32_t)frame_19 + (uint32_t)*(uint8_t *)frame_1c + (uint32_t)frame_15;
}

/* Stores 1 and 2 in two new blocks and adds them. */
uint64_t fresh(void)
{
    uint64_t local_1;
    uint64_t local_2;

    local_1 = malloc(4);
    local_2 = malloc(4);
    *(uint32_t *)local_2 = 2;
    *(uint32_t *)local_1 = 1;
    free(local_1);
    free(local_2);
    return 3;
}

/* Gives x back, and ends the program when x is 7. */
uint64_t stops(uint64_t x)
{
    uint64_t local_1;
    uint64_t local_2;

    if ((uint32_t)x == 7) {
        local_1 = exit(1);
        local_2 = local_1;
    } else {
        local_2 = x;
    }
    return local_2;
}

uint8_t main(uint32_t param_1, uint64_t param_2)
{
    uint64_t local_1;
    uint32_t local_2;
    uint64_t local_3;

    local_1 = length();
    local_2 = copied(param_1);
    local_3 = fresh();
    stops((uint64_t)param_1);
    printf("%d %d %d %d\n", (uint64_t)(uint32_t)local_1, (uint64_t)local_2, (uint64_t)(uint32_t)local_3, (uint64_t)param_1);
    return *(uint64_t *)param_2 == 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010924(void)
{
    uint64_t local_1;

    local_1 = (*(code *)DAT_01020b18)();
    return local_1;
}
