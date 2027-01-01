/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010814. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c -lpthread */

#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

uint64_t deposit(uint64_t param_1);

pthread_mutex_t balance_lock;
uint64_t balance; /* shared by main, deposit; guarded by balance_lock; read without it in main */

int main(void)
{
    uint64_t frame_8;
    uint64_t frame_28;

    pthread_create((pthread_t *)&frame_8, 0, (void *(*)(void *))deposit, (void *)5);
    pthread_create((pthread_t *)&frame_28, 0, (void *(*)(void *))deposit, (void *)7);
    pthread_join(frame_8, 0);
    pthread_join(frame_28, 0);
    printf("%ld\n", balance);
    return 0;
}

/* Adds to the balance while holding its lock. */
uint64_t deposit(uint64_t amount)
{
    pthread_mutex_lock(&balance_lock);
    balance = balance + amount;
    pthread_mutex_unlock(&balance_lock);
    return 0;
}
