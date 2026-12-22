uint64_t balance; /* shared by main, deposit; guarded by balance_lock; read without it in main */

uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

int main(void)
{
    uint64_t frame_8;
    uint64_t frame_28;

    pthread_create((pthread_t *)&frame_8, 0, (void *(*)(void *))deposit, (void *)5);
    pthread_create((pthread_t *)&frame_28, 0, (void *(*)(void *))deposit, (void *)7);
    pthread_join(frame_8, 0);
    pthread_join(frame_28, 0);
    printf("%ld\n", balance);
    return 0;
}

/* Adds to the balance while holding its lock. */
uint64_t deposit(uint64_t amount)
{
    pthread_mutex_lock((pthread_mutex_t *)balance_lock);
    balance = balance + amount;
    pthread_mutex_unlock((pthread_mutex_t *)balance_lock);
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

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_010209f8)[2])();
    return local_1;
}
