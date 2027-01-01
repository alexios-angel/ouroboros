/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010754. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c -lpthread */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef unsigned __int128 uint128_t __attribute__((aligned(1)));

uint64_t worker(int64_t param_1);

volatile uint64_t total; /* shared by main, worker; written without a lock */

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
