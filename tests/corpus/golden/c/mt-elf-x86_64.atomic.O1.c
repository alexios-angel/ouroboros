/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, entry, deregister_tm_clones,
   register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

extern int __printf_chk(int flag, const char *format, ...);

_Atomic uint64_t owner; /* shared by main, worker */
_Atomic uint64_t hits; /* shared by main, worker */

uint64_t bump(uint64_t param_1)
{
    uint64_t local_1;

    local_1 = atomic_fetch_add(&hits, param_1);
    return local_1;
}

uint8_t claim(uint64_t param_1)
{
    uint8_t local_1;

    local_1 = atomic_compare_exchange_strong(&owner, &(uint64_t){0}, param_1);
    return local_1;
}

uint64_t worker(uint64_t param_1)
{
    bump(1);
    claim(param_1);
    return 0;
}

uint64_t swap_owner(uint64_t param_1)
{
    uint64_t local_1;

    local_1 = atomic_exchange(&owner, param_1);
    return local_1;
}

int main(void)
{
    uint64_t frame_18;
    uint64_t local_1;

    pthread_create((pthread_t *)&frame_18, 0, (void *(*)(void *))worker, (void *)2);
    worker(1);
    pthread_join(frame_18, 0);
    local_1 = swap_owner(0);
    __printf_chk(2, "%ld %ld\n", hits, local_1);
    return 0;
}
