_Atomic uint64_t hits; /* shared by main, worker */
_Atomic uint64_t owner; /* shared by main, worker */

uint64_t entry(void)
{
    uint8_t stack_8[2147483640];

    return __libc_start_main(main, stack_0, stack_8, __libc_csu_init, __libc_csu_fini);
}

uint64_t bump(uint64_t param_1)
{
    return atomic_fetch_add(&hits, param_1);
}

uint64_t claim(uint64_t param_1)
{
    return (uint64_t)!!atomic_compare_exchange_strong(&owner, &(uint64_t){0}, param_1);
}

uint64_t swap_owner(uint64_t param_1)
{
    return atomic_exchange(&owner, param_1);
}

uint64_t main(void)
{
    uint64_t frame_8;

    pthread_create(&frame_8, 0, worker, 2);
    bump(1);
    claim(1);
    pthread_join(frame_8, 0);
    uint64_t local_1 = hits;
    printf("%ld %ld\n", local_1, swap_owner(0));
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
    return (*(code *)DAT_010209d8)();
}
