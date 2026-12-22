_Thread_local uint64_t mine;

uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

void FUN_0101065c(void)
{
    abort();
    return;
}

/* Adds to this thread's own count. */
uint64_t step(uint64_t by)
{
    uint64_t now;

    now = mine + by;
    mine = now;
    return now;
}

int main(void)
{
    uint64_t frame_18;
    uint64_t frame_20;
    uint64_t local_1;

    pthread_create((pthread_t *)&frame_18, 0, (void *(*)(void *))worker, (void *)10);
    pthread_join(frame_18, (void **)&frame_20);
    local_1 = step(1);
    printf("%ld %ld\n", local_1, frame_20);
    return 0;
}

uint64_t worker(uint64_t argument)
{
    uint64_t local_1;

    local_1 = step(argument);
    return local_1;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

void FUN_01010770(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010774(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_01020930)[2])();
    return local_1;
}
