/* Two threads add to a balance, each holding the same lock while it does. */
#include <pthread.h>
#include <stdio.h>

long balance;
pthread_mutex_t balance_lock = PTHREAD_MUTEX_INITIALIZER;

static void *deposit(void *argument) {
    long amount = (long)argument;
    pthread_mutex_lock(&balance_lock);
    balance += amount;
    pthread_mutex_unlock(&balance_lock);
    return 0;
}

int main(void) {
    pthread_t first, second;
    pthread_create(&first, 0, deposit, (void *)5);
    pthread_create(&second, 0, deposit, (void *)7);
    pthread_join(first, 0);
    pthread_join(second, 0);
    printf("%ld\n", balance);
    return 0;
}
