/* Each thread keeps its own count in a thread-local variable. */
#include <pthread.h>
#include <stdio.h>

static _Thread_local long mine = 3;

__attribute__((noinline)) long step(long by) {
    mine += by;
    return mine;
}

static void *worker(void *argument) { return (void *)step((long)argument); }

int main(void) {
    pthread_t other;
    void *theirs;
    pthread_create(&other, 0, worker, (void *)10);
    pthread_join(other, &theirs);
    printf("%ld %ld\n", step(1), (long)theirs);
    return 0;
}
