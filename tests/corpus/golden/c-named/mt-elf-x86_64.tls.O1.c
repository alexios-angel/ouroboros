/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, entry, deregister_tm_clones,
   register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

extern int __printf_chk(int flag, const char *format, ...);

_Thread_local uint64_t mine = 3;

/* Adds to this thread's own count. */
uint64_t step(uint64_t by)
{
    uint64_t now;

    now = by + mine;
    mine = now;
    return now;
}

uint64_t worker(uint64_t argument)
{
    uint64_t local_1;

    local_1 = step(argument);
    return local_1;
}

int main(void)
{
    uint64_t frame_20;
    uint64_t frame_18;
    uint64_t local_1;
    uint64_t local_2;

    pthread_create((pthread_t *)&frame_20, 0, (void *(*)(void *))worker, (void *)10);
    pthread_join(frame_20, (void **)&frame_18);
    local_1 = frame_18;
    local_2 = step(1);
    __printf_chk(2, "%ld %ld\n", local_2, local_1);
    return 0;
}
