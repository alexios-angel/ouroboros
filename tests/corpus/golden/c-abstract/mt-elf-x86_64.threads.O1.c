/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, entry, deregister_tm_clones,
   register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

volatile uint64_t total; /* shared by main, worker; written without a lock */

uint64_t worker(int64_t param_1)
{
    if (param_1 <= 0) return 0;
    uint64_t local_1 = 0;
    uint64_t local_2 = total;
    while (1) {
        uint64_t local_3 = local_1 + 1;
        local_2 += local_1;
        if (param_1 == local_3) break;
        local_1 = local_3;
    }
    total = local_2;
    return 0;
}

int main(void)
{
    uint64_t frame_20;
    uint64_t frame_18;

    pthread_create((pthread_t *)&frame_20, 0, (void *(*)(void *))worker, (void *)1000);
    pthread_create((pthread_t *)&frame_18, 0, (void *(*)(void *))worker, (void *)2000);
    pthread_join(frame_20, 0);
    pthread_join(frame_18, 0);
    printf("%ld\n", total);
    return 0;
}
