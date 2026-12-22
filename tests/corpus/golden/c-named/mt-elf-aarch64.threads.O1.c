volatile uint64_t total; /* shared by main, worker; written without a lock */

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

    pthread_create((pthread_t *)&frame_8, 0, (void *(*)(void *))worker, (void *)1000);
    pthread_create((pthread_t *)&frame_28, 0, (void *(*)(void *))worker, (void *)0x7d0);
    pthread_join(frame_8, 0);
    pthread_join(frame_28, 0);
    printf("%ld\n", total);
    return 0;
}

/* Adds 0 to count-1 to the shared total, with no lock. */
uint64_t worker(int64_t count)
{
    uint64_t local_1;
    uint64_t local_2;

    local_1 = count - 1;
    if (count >= 1) {
        local_2 = count - 2;
        total = total + count + (((local_1 * local_2) >> 1) | ((uint64_t)(((uint128_t)local_1 * (uint128_t)local_2) >> 64) << 63)) - 1;
    }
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

uint64_t FUN_01010754(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_01020910)[2])();
    return local_1;
}
