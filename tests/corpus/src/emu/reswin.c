/* Finds data kept in its own resources, by name and by number, checks each
   answer against what Windows documents, and exits with the number of the
   first check that failed (0 when all hold). Harmless: it reads itself. */
#include <string.h>
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

int main(void) {
  /* A name is found whatever its case; the data is the bytes the file holds. */
  HRSRC named = FindResourceA(NULL, "greeting", RT_RCDATA);
  CHECK(1, named != NULL);
  CHECK(2, SizeofResource(NULL, named) == 6);
  const char *text = LockResource(LoadResource(NULL, named));
  CHECK(3, text != NULL && memcmp(text, "hello\n", 6) == 0);

  /* A number is given as a small pointer, or spelled after a '#'. */
  HRSRC numbered = FindResourceA(NULL, MAKEINTRESOURCEA(7), RT_RCDATA);
  CHECK(4, numbered != NULL && numbered != named);
  CHECK(5, FindResourceA(NULL, "#7", RT_RCDATA) == numbered);
  CHECK(6, memcmp(LockResource(LoadResource(NULL, numbered)), "seven", 5) == 0);
  CHECK(7, FindResourceW(GetModuleHandleW(NULL), L"GREETING", MAKEINTRESOURCEW(10)) == named);

  /* What is not there is refused, and the error says which part was missing. */
  CHECK(8, FindResourceA(NULL, "nothing", RT_RCDATA) == NULL &&
               GetLastError() == ERROR_RESOURCE_NAME_NOT_FOUND);
  CHECK(9, FindResourceA(NULL, "greeting", RT_BITMAP) == NULL &&
               GetLastError() == ERROR_RESOURCE_TYPE_NOT_FOUND);
  return 0;
}
