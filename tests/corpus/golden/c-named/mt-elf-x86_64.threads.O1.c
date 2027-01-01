/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, entry, deregister_tm_clones,
   register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

extern int __printf_chk(int flag, const char *format, ...);

volatile uint64_t total; /* shared by main, worker; written without a lock */

/* Adds 0 to count-1 to the shared total, with no lock. */
uint64_t worker(int64_t count)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;

    if (count > 0) {
        local_1 = 0;
        local_2 = total;
        while (1) {
            local_3 = local_2 + local_1;
            local_4 = local_1 + 1;
            if (count == local_4) break;
            local_1 = local_4;
            local_2 = local_3;
        }
        total = local_3;
    }
    return 0;
}

int main(void)
{
    uint64_t frame_20;
    uint64_t frame_18;

    pthread_create((pthread_t *)&frame_20, 0, (void *(*)(void *))worker, (void *)1000);
    pthread_create((pthread_t *)&frame_18, 0, (void *(*)(void *))worker, (void *)0x7d0);
    pthread_join(frame_20, 0);
    pthread_join(frame_18, 0);
    __printf_chk(2, "%ld\n", total);
    return 0;
}
