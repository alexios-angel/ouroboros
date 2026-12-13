uint64_t entry(void)
{
    uint64_t local_1;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
    return local_1;
}

/* Starts a child process that runs /bin/true, and waits for it. */
uint64_t main(void)
{
    uint8_t frame_14;
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint8_t frame_13;

    *(uint32_t *)&frame_14 = 0;
    local_1 = fork();
    if ((uint32_t)local_1 == 0) {
        /* in the child process */
        execl("/bin/true", "true", 0);
        local_2 = _exit(127);
        local_3 = local_2;
    } else {
        /* in the parent process */
        waitpid(local_1, &frame_14, 0);
        printf("child %d\n", (uint64_t)frame_13);
        local_3 = 0;
    }
    return local_3;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t FUN_010106e4(void)
{
    uint64_t local_1;

    local_1 = (*(code *)DAT_010208b8)();
    return local_1;
}
