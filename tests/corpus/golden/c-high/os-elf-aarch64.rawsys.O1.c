uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

uint64_t say(uint64_t param_1, uint64_t param_2)
{
    return write(1, param_1, param_2);
}

uint64_t my_pid(void)
{
    return getpid();
}

uint64_t no_such_service(void)
{
    return syscall_0x1f3();
}

uint64_t thread_block(void)
{
    return __builtin_thread_pointer();
}

uint32_t main(void)
{
    say("hello\n", 6);
    int64_t local_1 = my_pid();
    uint64_t local_2 = no_such_service();
    uint32_t local_3 = local_1 <= 0 ? (uint32_t)(local_2 >> 63) : (uint32_t)(local_2 >> 63) + 1;
    return thread_block() == 0 ? local_3 : local_3 + 1;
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
    return (*(code *)DAT_010207c8)();
}
