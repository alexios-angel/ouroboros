uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

void FUN_01010744(void)
{
    abort();
    return;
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
    uint64_t frame_1c;

    frame_14 = x;
    memset(&frame_1c, 0, 8);
    memcpy(&frame_1c, &frame_14, 4);
    return (uint32_t)*(uint8_t *)((uint64_t)&frame_1c + 3) + (uint32_t)*(uint8_t *)&frame_1c + (uint32_t)*(uint8_t *)((uint64_t)&frame_1c + 7);
}

/* Stores 1 and 2 in two new blocks and adds them. */
uint64_t fresh(void)
{
    uint64_t local_1;
    uint64_t local_2;

    local_1 = (uint64_t)malloc(4);
    local_2 = (uint64_t)malloc(4);
    *(uint32_t *)local_2 = 2;
    *(uint32_t *)local_1 = 1;
    free((void *)local_1);
    free((void *)local_2);
    return 3;
}

/* Gives x back, and ends the program when x is 7. */
void stops(uint32_t x)
{
    if (x == 7) {
        exit(1);
    }
    return;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint32_t local_2;
    uint64_t local_3;

    local_1 = length();
    local_2 = copied(param_1);
    local_3 = fresh();
    stops(param_1);
    printf("%d %d %d %d\n", (uint64_t)(uint32_t)local_1, (uint64_t)local_2, (uint64_t)(uint32_t)local_3, (uint64_t)(uint32_t)param_1);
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

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_01020b08)[2])();
    return local_1;
}
