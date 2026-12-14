/* Makes threads and checks what each left behind: one started at once, one
   made suspended and resumed, and each one's exit code. Exits with the number
   of the first check that failed (0 when all hold). Harmless: the threads
   only add numbers. */
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static volatile LONG total;

static DWORD WINAPI adds(void *amount) {
  total += (LONG)(INT_PTR)amount;
  return 7 + (DWORD)(INT_PTR)amount;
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
  return 0;
}
