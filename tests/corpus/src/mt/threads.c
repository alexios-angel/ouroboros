/* Two threads each add to a total they share without any lock. */
#include <pthread.h>
#include <stdio.h>

long total;

static void *worker(void *argument) {
    long count = (long)argument;
    for (long i = 0; i < count; i++)
        total += i;
    return 0;
}

int main(void) {
    pthread_t first, second;
    pthread_create(&first, 0, worker, (void *)1000);
    pthread_create(&second, 0, worker, (void *)2000);
    pthread_join(first, 0);
    pthread_join(second, 0);
    printf("%ld\n", total);
    return 0;
}
