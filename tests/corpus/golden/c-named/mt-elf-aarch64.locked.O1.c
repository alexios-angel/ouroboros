uint64_t balance; /* shared by main, deposit; guarded by balance_lock; read without it in main */

uint64_t entry(void)
{
    uint64_t local_1;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
    return local_1;
}

uint64_t main(void)
{
    uint64_t frame_8;
    uint8_t frame_28[32];

    pthread_create(&frame_8, 0, deposit, 5);
    pthread_create(frame_28, 0, deposit, 7);
    pthread_join(frame_8, 0);
    pthread_join(*(uint64_t *)frame_28, 0);
    printf("%ld\n", balance);
    return 0;
}

/* Adds to the balance while holding its lock. */
uint64_t deposit(uint64_t amount)
{
    pthread_mutex_lock(&balance_lock);
    balance = balance + amount;
    pthread_mutex_unlock(&balance_lock);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010814(void)
{
    uint64_t local_1;

    local_1 = (*(code *)DAT_01020a08)();
    return local_1;
}
