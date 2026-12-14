/* Makes threads and checks what each left behind: one started at once, one
   made suspended and resumed, and each one's exit code. Exits with the number
   of the first check that failed (0 when all hold). Harmless: the threads
   only add numbers. */
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static volatile LONG total, shared;
static HANDLE ready;
static CRITICAL_SECTION lock;

static DWORD WINAPI adds(void *amount) {
  total += (LONG)(INT_PTR)amount;
  return 7 + (DWORD)(INT_PTR)amount;
}

static DWORD WINAPI signals(void *unused) {
  (void)unused;
  Sleep(1);
  SetEvent(ready);
  return 1;
}

static DWORD WINAPI counts(void *unused) {
  (void)unused;
  for (int i = 0; i < 3000; i++) {
    EnterCriticalSection(&lock);
    shared++;
    LeaveCriticalSection(&lock);
  }
  return 0;
}

int main(void) {
  DWORD id = 0, code = 0;
  HANDLE first = CreateThread(NULL, 0, adds, (void *)5, 0, &id);
  CHECK(1, first != NULL && id != 0);
  CHECK(2, WaitForSingleObject(first, INFINITE) == WAIT_OBJECT_0 && total == 5);
  CHECK(3, GetExitCodeThread(first, &code) && code == 12);

  HANDLE second = CreateThread(NULL, 0, adds, (void *)30, CREATE_SUSPENDED, NULL);
  CHECK(4, second != NULL && total == 5);
  CHECK(5, GetExitCodeThread(second, &code) && code == STILL_ACTIVE);
  CHECK(6, ResumeThread(second) == 1);
  CHECK(7, WaitForSingleObject(second, INFINITE) == WAIT_OBJECT_0 && total == 35);
  CHECK(8, GetExitCodeThread(second, &code) && code == 37);
  CHECK(9, CloseHandle(first) && CloseHandle(second));

  /* An event another thread sets, and one that resets itself once waited for. */
  ready = CreateEventA(NULL, FALSE, FALSE, NULL);
  CHECK(10, ready != NULL && WaitForSingleObject(ready, 0) == WAIT_TIMEOUT);
  HANDLE signaller = CreateThread(NULL, 0, signals, NULL, 0, NULL);
  CHECK(11, WaitForSingleObject(ready, INFINITE) == WAIT_OBJECT_0);
  CHECK(12, WaitForSingleObject(ready, 0) == WAIT_TIMEOUT);
  CHECK(13, WaitForSingleObject(signaller, INFINITE) == WAIT_OBJECT_0);

  /* Two threads that take turns under one lock. */
  InitializeCriticalSection(&lock);
  HANDLE pair[2];
  pair[0] = CreateThread(NULL, 0, counts, NULL, 0, NULL);
  pair[1] = CreateThread(NULL, 0, counts, NULL, 0, NULL);
  CHECK(14, WaitForMultipleObjects(2, pair, TRUE, INFINITE) == WAIT_OBJECT_0);
  CHECK(15, shared == 6000);

  /* A named mutex made twice is the first one again; a count lets so many through. */
  HANDLE once = CreateMutexA(NULL, TRUE, "ouro-fixture");
  CHECK(16, once != NULL && GetLastError() == 0);
  HANDLE again = CreateMutexA(NULL, FALSE, "ouro-fixture");
  CHECK(17, again != NULL && GetLastError() == ERROR_ALREADY_EXISTS);
  CHECK(18, ReleaseMutex(once));
  LONG before = 9;
  HANDLE count = CreateSemaphoreA(NULL, 1, 2, NULL);
  CHECK(19, WaitForSingleObject(count, 0) == WAIT_OBJECT_0);
  CHECK(20, WaitForSingleObject(count, 0) == WAIT_TIMEOUT);
  CHECK(21, ReleaseSemaphore(count, 1, &before) && before == 0);
  CHECK(22, !ReleaseSemaphore(count, 5, NULL));
  HANDLE either[2] = {ready, count};
  CHECK(23, WaitForMultipleObjects(2, either, FALSE, 0) == WAIT_OBJECT_0 + 1);
  return 0;
}
