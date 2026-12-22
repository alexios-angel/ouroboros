uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

/* Writes text to standard output with a raw write system call. */
uint64_t say(uint64_t text, uint64_t length)
{
    uint64_t written;

    written = write(1, (void *)text, length);
    return written;
}

/* Asks the kernel for the process id directly. */
uint64_t my_pid(void)
{
    uint64_t pid;

    pid = getpid();
    return pid;
}

/* Asks for a service number the kernel does not have. */
uint64_t no_such_service(void)
{
    uint64_t answer;

    answer = syscall(499);
    return answer;
}

uint64_t thread_block(void)
{
    return (uint64_t)__builtin_thread_pointer();
}

int main(void)
{
    int64_t pid;
    uint64_t answer;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;

    say((uint64_t)"hello\n", 6);
    pid = my_pid();
    answer = no_such_service();
    if (pid <= 0) {
        local_3 = answer >> 63;
    } else {
        local_3 = (uint32_t)(answer >> 63) + 1;
    }
    local_4 = thread_block();
    if (local_4 == 0) {
        local_5 = local_3;
    } else {
        local_5 = local_3 + 1;
    }
    return local_5;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010644(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_010207b8)[2])();
    return local_1;
}
