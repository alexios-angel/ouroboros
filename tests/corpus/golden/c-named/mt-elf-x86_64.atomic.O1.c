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

/* Adds to the shared counter atomically and gives what it held before. */
uint64_t bump(uint64_t by)
{
    uint64_t before;

    before = atomic_fetch_add(&hits, by);
    return before;
}

/* Takes ownership if nobody has it yet. */
uint8_t claim(uint64_t me)
{
    uint8_t local_1;

    local_1 = atomic_compare_exchange_strong(&owner, &(uint64_t){0}, me);
    return local_1;
}

/* What each thread runs: one bump and one claim. */
uint64_t worker(uint64_t argument)
{
    bump(1);
    claim(argument);
    return 0;
}

/* Sets the owner and gives the previous one. */
uint64_t swap_owner(uint64_t me)
{
    uint64_t previous;

    previous = atomic_exchange(&owner, me);
    return previous;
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
