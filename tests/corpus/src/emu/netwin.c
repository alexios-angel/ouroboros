/* Builds text with wsprintf, converts a date both ways, and asks WinHTTP for
   the front page of a host kept for examples, checking each answer against
   what Windows documents. Exits with the number of the first check that
   failed (0 when all hold). Harmless: one plain GET, and in the emulator's
   tests nothing is sent at all. */
#include <string.h>
#include <windows.h>
#include <winhttp.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

int main(void) {
  char text[64];
  CHECK(1, wsprintfA(text, "%s-%d-%04x-%c|%5u|%-3s|", "ab", -5, 0x2f, 'z', 42u, "q") == 23 &&
               strcmp(text, "ab--5-002f-z|   42|q  |") == 0);
  WCHAR wide[16];
  CHECK(2, wsprintfW(wide, L"%s:%u", L"w", 7u) == 3 && wide[0] == 'w' && wide[1] == ':' &&
               wide[2] == '7' && wide[3] == 0);

  /* The sixth of January 2000 was a Thursday; a file time counts from 1601. */
  SYSTEMTIME day = {2000, 1, 0, 6, 0, 0, 0, 0}, back;
  FILETIME ticks;
  CHECK(3, SystemTimeToFileTime(&day, &ticks) &&
               (((ULONGLONG)ticks.dwHighDateTime << 32) | ticks.dwLowDateTime) ==
                   125915904000000000ULL);
  CHECK(4, FileTimeToSystemTime(&ticks, &back) && back.wYear == 2000 && back.wDay == 6 &&
               back.wDayOfWeek == 4);
  day.wMonth = 13;
  CHECK(5, !SystemTimeToFileTime(&day, &ticks));

  HINTERNET session = WinHttpOpen(L"fixture", 0, NULL, NULL, 0);
  CHECK(6, session != NULL);
  HINTERNET host = WinHttpConnect(session, L"example.com", 80, 0);
  CHECK(7, host != NULL);
  HINTERNET request = WinHttpOpenRequest(host, L"GET", L"/", NULL, NULL, NULL, 0);
  CHECK(8, request != NULL);
  CHECK(9, WinHttpSendRequest(request, NULL, 0, NULL, 0, 0, 0) &&
               WinHttpReceiveResponse(request, NULL));
  DWORD status = 0, size = sizeof status, got = 1;
  CHECK(10, WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                                NULL, &status, &size, NULL) && status == 200);
  CHECK(11, WinHttpReadData(request, text, sizeof text, &got) && got == 0);
  CHECK(12, WinHttpCloseHandle(request) && WinHttpCloseHandle(host) && WinHttpCloseHandle(session));
  return 0;
}
