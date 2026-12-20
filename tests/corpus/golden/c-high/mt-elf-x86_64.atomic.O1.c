_Atomic uint64_t owner; /* shared by main, worker */
_Atomic uint64_t hits; /* shared by main, worker */

uint64_t _init(void)
{
    uint64_t local_1 = DAT_00103fe8;
    if (local_1 == 0) return local_1;
    return __gmon_start__();
}

uint64_t FUN_00101020(void)
{
    return (*(code *)DAT_00103fb0)();
}

uint64_t FUN_00101030(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101040(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101050(void)
{
    return FUN_00101020();
}

uint64_t FUN_00101060(void)
{
    return FUN_00101020();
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
    if (completed.0 != 0) return in_RAX;
    if (DAT_00103ff8 != 0) {
        __cxa_finalize(__dso_handle);
    }
    uint64_t local_1 = deregister_tm_clones();
    completed.0 = 1;
    return local_1;
}

uint64_t frame_dummy(void)
{
    return register_tm_clones();
}

uint64_t bump(uint64_t param_1)
{
    return atomic_fetch_add(&hits, param_1);
}

uint8_t claim(uint64_t param_1)
{
    return atomic_compare_exchange_strong(&owner, &(uint64_t){0}, param_1);
}

uint64_t worker(uint64_t param_1)
{
    bump(1);
    claim(param_1);
    return 0;
}

uint64_t swap_owner(uint64_t param_1)
{
    return atomic_exchange(&owner, param_1);
}

uint64_t main(void)
{
    uint64_t frame_18;

    pthread_create(&frame_18, 0, worker, 2);
    worker(1);
    pthread_join(frame_18, 0);
    uint64_t local_1 = swap_owner(0);
    __printf_chk(2, "%ld %ld\n", hits, local_1);
    return 0;
}

void _fini(void)
{
}
