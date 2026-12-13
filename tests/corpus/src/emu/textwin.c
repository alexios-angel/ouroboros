/* Asks Windows about text, memory and the time, checks each answer against
   what Windows documents, and exits with the number of the first check that
   failed (0 when all hold). Harmless: it asks and compares. */
#include <string.h>
#include <wchar.h>
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

int main(void) {
  /* The kinds of character, one word of flags each. */
  WORD kinds[5];
  CHECK(1, GetStringTypeW(CT_CTYPE1, L"A a0!", 5, kinds));
  CHECK(2, (kinds[0] & (C1_UPPER | C1_ALPHA | C1_XDIGIT)) == (C1_UPPER | C1_ALPHA | C1_XDIGIT));
  CHECK(3, (kinds[1] & (C1_SPACE | C1_BLANK)) == (C1_SPACE | C1_BLANK));
  CHECK(4, (kinds[2] & C1_LOWER) && !(kinds[2] & C1_UPPER));
  CHECK(5, (kinds[3] & C1_DIGIT) && (kinds[4] & C1_PUNCT) && !(kinds[4] & C1_ALPHA));
  CHECK(6, !GetStringTypeW(CT_CTYPE1, NULL, 1, kinds) &&
               GetLastError() == ERROR_INVALID_PARAMETER);

  /* Lengths and comparisons. */
  CHECK(7, wcslen(L"seven") == 5 && wcslen(L"") == 0);
  CHECK(8, _stricmp("Hello", "hELLO") == 0 && _stricmp("abc", "abd") < 0);
  CHECK(9, lstrcmpiA("Zebra", "zebra") == 0);

  /* A pointer into the program can be read; one into nothing cannot. */
  CHECK(10, !IsBadReadPtr(kinds, sizeof kinds) && IsBadReadPtr((void *)0x10, 4));
  CHECK(11, AreFileApisANSI());

  /* The date is a real one, and the two clocks agree on the year. */
  SYSTEMTIME local, utc;
  GetLocalTime(&local);
  GetSystemTime(&utc);
  CHECK(12, local.wYear >= 2020 && local.wMonth >= 1 && local.wMonth <= 12);
  CHECK(13, local.wDay >= 1 && local.wDay <= 31 && local.wHour < 24 && utc.wYear == local.wYear);
  return 0;
}
