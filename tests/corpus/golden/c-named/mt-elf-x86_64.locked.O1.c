/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, FUN_00101070, FUN_00101080, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

extern int __printf_chk(int flag, const char *format, ...);

pthread_mutex_t balance_lock;
uint64_t balance; /* shared by main, deposit; guarded by balance_lock; read without it in main */

/* Adds to the balance while holding its lock. */
uint64_t deposit(uint64_t amount)
{
    pthread_mutex_lock(&balance_lock);
    balance = balance + amount;
    pthread_mutex_unlock(&balance_lock);
    return 0;
}

int main(void)
{
    uint64_t frame_20;
    uint64_t frame_18;

    pthread_create((pthread_t *)&frame_20, 0, (void *(*)(void *))deposit, (void *)5);
    pthread_create((pthread_t *)&frame_18, 0, (void *(*)(void *))deposit, (void *)7);
    pthread_join(frame_20, 0);
    pthread_join(frame_18, 0);
    __printf_chk(2, "%ld\n", balance);
    return 0;
}
