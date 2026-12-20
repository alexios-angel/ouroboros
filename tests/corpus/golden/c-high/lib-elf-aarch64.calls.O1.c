/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010924. */

uint64_t FUN_01010744(void)
{
    return abort();
}

uint64_t length(void)
{
    return strlen("hello");
}

uint32_t copied(uint32_t param_1)
{
    uint32_t frame_14;
    uint8_t frame_1c[8];

    frame_14 = param_1;
    memset(frame_1c, 0, 8);
    memcpy(frame_1c, &frame_14, 4);
    return (uint32_t)frame_1c[3] + (uint32_t)frame_1c[0] + (uint32_t)frame_1c[7];
}

uint64_t fresh(void)
{
    uint32_t *local_1 = (uint32_t *)malloc(4);
    uint32_t *local_2 = (uint32_t *)malloc(4);
    *local_2 = 2;
    *local_1 = 1;
    free(local_1);
    free(local_2);
    return 3;
}

uint64_t stops(uint64_t param_1)
{
    if ((uint32_t)param_1 != 7) return param_1;
    return exit(1);
}

int main(uint32_t argc, char **argv)
{
    uint32_t local_1 = length();
    uint32_t local_2 = copied(argc);
    uint32_t local_3 = fresh();
    stops((uint64_t)argc);
    printf("%d %d %d %d\n", local_1, local_2, local_3, argc);
    return *argv == 0;
}
