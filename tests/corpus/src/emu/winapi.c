/* Calls the Windows functions a C runtime calls while it starts, checks each
   answer against what Windows documents, and exits with the number of the
   first check that failed (0 when all hold). Harmless: it asks and compares. */
#include <string.h>
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

int main(void) {
  /* Thread-local slots: a new slot reads as zero, and keeps what is stored. */
  DWORD slot = TlsAlloc();
  CHECK(1, slot != TLS_OUT_OF_INDEXES && TlsGetValue(slot) == NULL);
  CHECK(2, TlsSetValue(slot, (void *)0x1234) && TlsGetValue(slot) == (void *)0x1234);
  DWORD fiber = FlsAlloc(NULL);
  CHECK(3, FlsSetValue(fiber, (void *)7) && FlsGetValue(fiber) == (void *)7);

  /* Pointer encoding undoes itself. */
  CHECK(4, DecodePointer(EncodePointer((void *)0x4567)) == (void *)0x4567);

  /* The heap: a block has the size asked for, and keeps its bytes when it grows. */
  HANDLE heap = GetProcessHeap();
  char *block = HeapAlloc(heap, HEAP_ZERO_MEMORY, 24);
  CHECK(5, block && HeapSize(heap, 0, block) == 24 && block[23] == 0);
  memcpy(block, "kept", 5);
  block = HeapReAlloc(heap, 0, block, 4000);
  CHECK(6, block && HeapSize(heap, 0, block) == 4000 && !strcmp(block, "kept"));
  CHECK(7, HeapFree(heap, 0, block));

  /* Text between the two encodings, with and without a buffer. */
  wchar_t wide[16];
  char narrow[16];
  CHECK(8, MultiByteToWideChar(CP_ACP, 0, "hello", -1, NULL, 0) == 6);
  CHECK(9, MultiByteToWideChar(CP_ACP, 0, "hello", -1, wide, 16) == 6 && wide[4] == L'o');
  CHECK(10, WideCharToMultiByte(CP_ACP, 0, wide, -1, narrow, 16, NULL, NULL) == 6);
  CHECK(11, !strcmp(narrow, "hello") && lstrlenW(wide) == 5);
  CHECK(12, MultiByteToWideChar(CP_ACP, 0, "hello", -1, wide, 2) == 0 &&
                GetLastError() == ERROR_INSUFFICIENT_BUFFER);

  /* Code pages. */
  CPINFO pages;
  CHECK(13, GetACP() == 1252 && GetCPInfo(GetACP(), &pages) && pages.MaxCharSize == 1);
  CHECK(14, IsValidCodePage(1252) && !GetCPInfo(1, NULL) &&
                GetLastError() == ERROR_INVALID_PARAMETER);

  /* Standard handles are character devices; start-up information says its size. */
  CHECK(15, GetFileType(GetStdHandle(STD_OUTPUT_HANDLE)) == FILE_TYPE_CHAR);
  STARTUPINFOW started;
  GetStartupInfoW(&started);
  CHECK(16, started.cb == sizeof started);

  /* The program's own name and its environment. */
  wchar_t path[260];
  DWORD length = GetModuleFileNameW(NULL, path, 260);
  CHECK(17, length > 4 && path[length] == 0 && path[1] == L':');
  wchar_t *environment = GetEnvironmentStringsW();
  CHECK(18, environment && FreeEnvironmentStringsW(environment));
  CHECK(19, GetEnvironmentVariableW(L"NOT_SET_ANYWHERE", path, 260) == 0 &&
                GetLastError() == ERROR_ENVVAR_NOT_FOUND);

  /* Modules by handle and by name. */
  HMODULE self = GetModuleHandleW(NULL);
  HMODULE again = NULL;
  CHECK(20, self && GetModuleHandleExW(0, NULL, &again) && again == self);
  CHECK(21, *(unsigned short *)self == 0x5A4D); /* the image starts with "MZ" */

  /* Counters go forward. */
  LARGE_INTEGER first, second;
  QueryPerformanceCounter(&first);
  QueryPerformanceCounter(&second);
  CHECK(22, second.QuadPart >= first.QuadPart && GetCurrentProcessId() != 0);

  /* A list head starts empty; a critical section can be entered and left. */
  SLIST_HEADER list;
  InitializeSListHead(&list);
  CHECK(23, QueryDepthSList(&list) == 0);
  CRITICAL_SECTION section;
  CHECK(24, InitializeCriticalSectionAndSpinCount(&section, 4000));
  EnterCriticalSection(&section);
  LeaveCriticalSection(&section);
  DeleteCriticalSection(&section);
  CHECK(25, TlsFree(slot) && FlsFree(fiber));
  return 0;
}
