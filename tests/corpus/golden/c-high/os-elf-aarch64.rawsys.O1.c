uint64_t entry(void)
{
    uint64_t local_1;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
    return local_1;
}

uint64_t say(uint64_t param_1, uint64_t param_2)
{
    uint64_t local_1;

    local_1 = write(1, param_1, param_2);
    return local_1;
}

uint64_t my_pid(void)
{
    uint64_t local_1;

    local_1 = getpid();
    return local_1;
}

uint64_t no_such_service(void)
{
    uint64_t local_1;

    local_1 = syscall_0x1f3();
    return local_1;
}

uint64_t thread_block(void)
{
    return __builtin_thread_pointer();
}

uint32_t main(void)
{
    int64_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;

    say("hello\n", 6);
    local_1 = my_pid();
    local_2 = no_such_service();
    if (local_1 <= 0) {
        local_3 = (uint32_t)(local_2 >> 63);
    } else {
        local_3 = (uint32_t)(local_2 >> 63) + 1;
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

    local_1 = (*(code *)DAT_010207c8)();
    return local_1;
}
