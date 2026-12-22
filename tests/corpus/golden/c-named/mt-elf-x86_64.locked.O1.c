uint64_t balance; /* shared by main, deposit; guarded by balance_lock; read without it in main */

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

    local_1 = ((uint64_t (*)(void))DAT_00103fa0)();
    return local_1;
}

uint64_t FUN_00101030(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101040(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101050(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101060(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101070(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101080(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

void entry(void)
{
    uint8_t stack_8[2147483640];
    uint64_t local_1;
    uint64_t local_2;

    local_1 = stack_8 & 0xfffffffffffffff0;
    local_2 = local_1 - 8;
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
    uint64_t local_2;

    if (completed.0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        local_2 = deregister_tm_clones();
        completed.0 = 1;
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

/* Adds to the balance while holding its lock. */
uint64_t deposit(uint64_t amount)
{
    pthread_mutex_lock(&balance_lock);
    balance = balance + amount;
    pthread_mutex_unlock(&balance_lock);
    return 0;
}

uint64_t main(void)
{
    uint64_t frame_20;
    uint64_t frame_18;

    pthread_create(&frame_20, 0, deposit, 5);
    pthread_create(&frame_18, 0, deposit, 7);
    pthread_join(frame_20, 0);
    pthread_join(frame_18, 0);
    __printf_chk(2, "%ld\n", balance);
    return 0;
}

void _fini(void)
{
    return;
}
