/* Left out as start-up code the C library and the linker add: entry, FUN_0101065c,
   __libc_csu_init, __libc_csu_fini, FUN_01010770, FUN_01010774. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c -lpthread */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

uint64_t worker(uint64_t param_1);

_Thread_local uint64_t mine = 3;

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
