/* A counter two threads change with atomic operations only. */
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>

atomic_long hits;
atomic_long owner;

__attribute__((noinline)) long bump(long by) { return atomic_fetch_add(&hits, by); }

__attribute__((noinline)) int claim(long me) {
    long nobody = 0;
    return atomic_compare_exchange_strong(&owner, &nobody, me);
}

__attribute__((noinline)) long swap_owner(long me) { return atomic_exchange(&owner, me); }

static void *worker(void *argument) {
    bump(1);
    claim((long)argument);
    return 0;
}

int main(void) {
    pthread_t other;
    pthread_create(&other, 0, worker, (void *)2);
    worker((void *)1);
    pthread_join(other, 0);
    printf("%ld %ld\n", atomic_load(&hits), swap_owner(0));
    return 0;
}
