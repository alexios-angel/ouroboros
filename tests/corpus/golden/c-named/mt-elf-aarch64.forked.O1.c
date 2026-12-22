uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

/* Starts a child process that runs /bin/true, and waits for it. */
int main(void)
{
    uint32_t frame_14;
    uint32_t local_1;
    uint64_t local_2;

    frame_14 = 0;
    local_1 = fork();
    if (local_1 == 0) {
        /* in the child process */
        execl("/bin/true", "true", 0);
        _exit(127);
    } else {
        /* in the parent process */
        waitpid(local_1, (int *)&frame_14, 0);
        printf("child %d\n", (uint64_t)*(uint8_t *)((uint64_t)&frame_14 + 1));
        local_2 = 0;
    }
    return local_2;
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

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_010208a8)[2])();
    return local_1;
}
