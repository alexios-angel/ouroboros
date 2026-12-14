/* Checks what threads do beyond starting and waiting: a sleep moves the clock,
   a higher priority goes first, a condition variable and a wait on an address
   hand work over, the system's pool and timers call back, and fibers switch.
   Exits with the number of the first check that failed (0 when all hold).
   Harmless: the threads only count. */
#define _WIN32_WINNT 0x0602
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static volatile LONG low_count, seen_low, stop, word, pooled, queued;
static CONDITION_VARIABLE ready;
static CRITICAL_SECTION lock;
static HANDLE rang, came, told;
static void *first_fiber;
static int fiber_total;

static DWORD WINAPI low(void *unused) {
  (void)unused;
  while (!stop)
    InterlockedIncrement(&low_count);
  return 0;
}

static DWORD WINAPI high(void *unused) {
  (void)unused;
  for (volatile int i = 0; i < 4000; i++) /* fewer turns than a starved thread waits */
    ;
  seen_low = low_count;
  return 0;
}

static DWORD WINAPI naps(void *unused) {
  (void)unused;
  Sleep(50);
  return 0;
}

static DWORD WINAPI produces(void *unused) {
  (void)unused;
  EnterCriticalSection(&lock);
  queued = 3;
  LeaveCriticalSection(&lock);
  WakeConditionVariable(&ready);
  return 0;
}

static DWORD WINAPI sets_word(void *unused) {
  (void)unused;
  word = 1;
  WakeByAddressSingle((void *)&word);
  return 0;
}

static DWORD WINAPI queued_work(void *event) {
  SetEvent((HANDLE)event);
  return 0;
}

static VOID CALLBACK pool_work(PTP_CALLBACK_INSTANCE instance, PVOID amount, PTP_WORK work) {
  (void)instance;
  (void)work;
  InterlockedExchangeAdd(&pooled, (LONG)(INT_PTR)amount);
}

static VOID CALLBACK rings(PVOID event, BOOLEAN fired) {
  if (fired)
    SetEvent((HANDLE)event);
}

static VOID CALLBACK tells(PVOID event, BOOLEAN timed_out) {
  if (!timed_out)
    SetEvent((HANDLE)event);
}

static VOID CALLBACK fiber(void *amount) {
  fiber_total += (int)(INT_PTR)amount + (int)(INT_PTR)GetFiberData();
  SwitchToFiber(first_fiber);
  fiber_total += 2;
  SwitchToFiber(first_fiber);
}

int main(void) {
  /* A sleep takes its time on the clock, alone and beside another thread. */
  DWORD before = GetTickCount();
  Sleep(500);
  DWORD took = GetTickCount() - before;
  CHECK(1, took >= 500 && took < 600);
  before = GetTickCount();
  HANDLE napper = CreateThread(NULL, 0, naps, NULL, 0, NULL);
  CHECK(2, WaitForSingleObject(napper, INFINITE) == WAIT_OBJECT_0);
  took = GetTickCount() - before;
  CHECK(3, took >= 50 && took < 150);

  /* The thread of lower priority does not run while a higher one can. */
  HANDLE slow = CreateThread(NULL, 0, low, NULL, CREATE_SUSPENDED, NULL);
  CHECK(4, SetThreadPriority(slow, THREAD_PRIORITY_LOWEST));
  CHECK(5, GetThreadPriority(slow) == THREAD_PRIORITY_LOWEST);
  ResumeThread(slow);
  HANDLE fast = CreateThread(NULL, 0, high, NULL, CREATE_SUSPENDED, NULL);
  SetThreadPriority(fast, THREAD_PRIORITY_HIGHEST);
  ResumeThread(fast);
  CHECK(6, WaitForSingleObject(fast, INFINITE) == WAIT_OBJECT_0 && seen_low == 0);
  Sleep(5); /* now nothing higher can run, so the lower thread does */
  stop = 1;
  CHECK(7, WaitForSingleObject(slow, INFINITE) == WAIT_OBJECT_0 && low_count > 0);

  /* A condition variable: the lock is given up for the wait and held again after. */
  InitializeCriticalSection(&lock);
  InitializeConditionVariable(&ready);
  EnterCriticalSection(&lock);
  HANDLE producer = CreateThread(NULL, 0, produces, NULL, 0, NULL);
  while (queued == 0)
    CHECK(8, SleepConditionVariableCS(&ready, &lock, INFINITE));
  CHECK(9, queued == 3);
  LeaveCriticalSection(&lock);
  WaitForSingleObject(producer, INFINITE);

  /* A wait on a word of memory. */
  LONG zero = 0;
  HANDLE setter = CreateThread(NULL, 0, sets_word, NULL, 0, NULL);
  while (word == 0)
    WaitOnAddress((void *)&word, &zero, sizeof word, INFINITE);
  CHECK(10, word == 1 && WaitForSingleObject(setter, INFINITE) == WAIT_OBJECT_0);

  /* Work for the pool, a timer and a registered wait. */
  rang = CreateEventA(NULL, TRUE, FALSE, NULL);
  came = CreateEventA(NULL, TRUE, FALSE, NULL);
  told = CreateEventA(NULL, TRUE, FALSE, NULL);
  CHECK(11, QueueUserWorkItem(queued_work, came, 0));
  CHECK(12, WaitForSingleObject(came, INFINITE) == WAIT_OBJECT_0);
  PTP_WORK work = CreateThreadpoolWork(pool_work, (PVOID)7, NULL);
  CHECK(13, work != NULL);
  SubmitThreadpoolWork(work);
  SubmitThreadpoolWork(work);
  WaitForThreadpoolWorkCallbacks(work, FALSE);
  CHECK(14, pooled == 14);
  CloseThreadpoolWork(work);
  HANDLE timer = NULL, waiter = NULL;
  before = GetTickCount();
  CHECK(15, CreateTimerQueueTimer(&timer, NULL, rings, rang, 100, 0, 0) && timer);
  CHECK(16, WaitForSingleObject(rang, INFINITE) == WAIT_OBJECT_0);
  CHECK(17, GetTickCount() - before >= 100);
  ResetEvent(came);
  CHECK(18, RegisterWaitForSingleObject(&waiter, came, tells, told, INFINITE,
                                        WT_EXECUTEONLYONCE) && waiter);
  CHECK(19, WaitForSingleObject(told, 0) == WAIT_TIMEOUT);
  SetEvent(came);
  CHECK(20, WaitForSingleObject(told, INFINITE) == WAIT_OBJECT_0);

  /* Fibers: each goes on where it left off. */
  first_fiber = ConvertThreadToFiber((void *)1);
  CHECK(21, first_fiber != NULL && GetCurrentFiber() == first_fiber && IsThreadAFiber());
  void *other = CreateFiber(0, fiber, (void *)20);
  CHECK(22, other != NULL);
  SwitchToFiber(other);
  CHECK(23, fiber_total == 40 && GetCurrentFiber() == first_fiber);
  SwitchToFiber(other);
  CHECK(24, fiber_total == 42 && GetFiberData() == (void *)1);
  DeleteFiber(other);
  return 0;
}
