uint64_t _init(void)
{
    uint64_t local_1 = DAT_00103fe8;
    uint64_t local_2;
    if (local_1 == 0) {
        local_2 = local_1;
    } else {
        local_2 = __gmon_start__();
    }
    return local_2;
}

uint64_t FUN_00101020(void)
{
    return (*(code *)DAT_00103fd0)();
}

void entry(void)
{
    uint8_t stack_8[2147483640];

    uint64_t local_1 = stack_8 & 0xfffffffffffffff0;
    uint64_t local_2 = local_1 - 8;
    *(uint64_t *)local_2 = in_RAX;
    *(uint64_t *)(local_1 - 16) = local_2;
    __libc_start_main(main, stack_0, stack_8, 0, 0);
}

uint64_t deregister_tm_clones(void)
{
    return 0x104010;
}

uint64_t register_tm_clones(void)
{
    return 0;
}

uint64_t __do_global_dtors_aux(void)
{
    uint64_t local_1;

    if (completed.0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        uint64_t local_2 = deregister_tm_clones();
        completed.0 = 1;
        local_1 = local_2;
    }
    return local_1;
}

uint64_t frame_dummy(void)
{
    return register_tm_clones();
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
    return (uint32_t)(0 < local_1) + (uint32_t)(local_2 >> 63) + 1 - (uint32_t)(thread_block() == 0);
}

void _fini(void)
{
    return;
}
