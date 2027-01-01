/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010800, FUN_01010804. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c -lpthread */

#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

uint64_t worker(uint64_t param_1);

_Atomic uint64_t hits; /* shared by main, worker */
_Atomic uint64_t owner; /* shared by main, worker */

/* Adds to the shared counter atomically and gives what it held before. */
uint64_t bump(uint64_t by)
{
    uint64_t before;

    before = atomic_fetch_add(&hits, by);
    return before;
}

/* Takes ownership if nobody has it yet. */
uint64_t claim(uint64_t me)
{
    uint8_t local_1;
    uint64_t local_2;

    local_1 = atomic_compare_exchange_strong(&owner, &(uint64_t){0}, me);
    if (!local_1) {
        local_2 = 0;
    } else {
        local_2 = 1;
    }
    return local_2;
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

/* What each thread runs: one bump and one claim. */
uint64_t worker(uint64_t argument)
{
    bump(1);
    claim(argument);
    return 0;
}
