_Atomic uint64_t hits; /* shared by main, worker */
_Atomic uint64_t owner; /* shared by main, worker */

uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

uint64_t bump(uint64_t param_1)
{
    uint64_t local_1;

    local_1 = atomic_fetch_add(&hits, param_1);
    return local_1;
}

uint64_t claim(uint64_t param_1)
{
    uint8_t local_1;
    uint64_t local_2;

    local_1 = atomic_compare_exchange_strong(&owner, &(uint64_t){0}, param_1);
    if (!local_1) {
        local_2 = 0;
    } else {
        local_2 = 1;
    }
    return local_2;
}

uint64_t swap_owner(uint64_t param_1)
{
    uint64_t local_1;

    local_1 = atomic_exchange(&owner, param_1);
    return local_1;
}

int main(void)
{
    uint64_t frame_8;
    uint64_t local_1;
    uint64_t local_2;

    pthread_create((pthread_t *)&frame_8, 0, (void *(*)(void *))worker, (void *)2);
    bump(1);
    claim(1);
    pthread_join(frame_8, 0);
    local_1 = hits;
    local_2 = swap_owner(0);
    printf("%ld %ld\n", local_1, local_2);
    return 0;
}

uint64_t worker(uint64_t param_1)
{
    bump(1);
    claim(param_1);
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

void FUN_01010800(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010804(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_010209c8)[2])();
    return local_1;
}
