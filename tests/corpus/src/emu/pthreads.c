/* POSIX threads: two that share a lock and give a value back, and one that
   hands work over through a condition. Returns the number of the first check
   that failed (0 when all hold). Harmless: the threads only count. */
#include <pthread.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ready = PTHREAD_COND_INITIALIZER;
static volatile long shared;
static volatile int queued;

static void *counts(void *amount) {
  for (int i = 0; i < 3000; i++) {
    pthread_mutex_lock(&lock);
    shared++;
    pthread_mutex_unlock(&lock);
  }
  return (void *)((long)amount + 7);
}

static void *produces(void *unused) {
  (void)unused;
  pthread_mutex_lock(&lock);
  queued = 3;
  pthread_mutex_unlock(&lock);
  pthread_cond_signal(&ready);
  return 0;
}

int main(void) {
  pthread_t first, second, producer;
  void *gave_first = 0, *gave_second = 0;
  CHECK(1, pthread_create(&first, 0, counts, (void *)1) == 0);
  CHECK(2, pthread_create(&second, 0, counts, (void *)2) == 0);
  CHECK(3, pthread_join(first, &gave_first) == 0 && pthread_join(second, &gave_second) == 0);
  CHECK(4, gave_first == (void *)8 && gave_second == (void *)9 && shared == 6000);
  pthread_mutex_lock(&lock);
  CHECK(5, pthread_create(&producer, 0, produces, 0) == 0);
  while (!queued)
    pthread_cond_wait(&ready, &lock);
  CHECK(6, queued == 3);
  pthread_mutex_unlock(&lock);
  CHECK(7, pthread_join(producer, 0) == 0);
  return 0;
}
