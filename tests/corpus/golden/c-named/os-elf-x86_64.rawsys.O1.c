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

    local_1 = ((uint64_t (*)(void))DAT_00103fd0)();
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
    uint64_t local_3;

    say((uint64_t)"hello\n", 6);
    pid = my_pid();
    answer = no_such_service();
    local_3 = thread_block();
    return (uint32_t)(0 < pid) + (uint32_t)(answer >> 63) + 1 - (uint32_t)(local_3 == 0);
}

void _fini(void)
{
    return;
}
