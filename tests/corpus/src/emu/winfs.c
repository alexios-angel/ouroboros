/* Makes a file in the temporary directory and a key under its own name in the
   registry, checks every answer against what Windows documents, removes the
   file, and exits with the number of the first check that failed (0 when all
   hold). Harmless: it touches only what it made. */
#include <string.h>
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

int main(void) {
  char path[MAX_PATH], back[32];
  DWORD length = GetTempPathA(MAX_PATH, path), done = 0;
  CHECK(1, length > 3 && length < MAX_PATH - 20 && path[length - 1] == '\\');
  CHECK(2, GetTempPathA(2, back) == length + 1);
  strcat(path, "ouro-fixture.txt");

  /* A file that is not there, then made, written, read back and removed. */
  CHECK(3, GetFileAttributesA(path) == INVALID_FILE_ATTRIBUTES &&
               GetLastError() == ERROR_FILE_NOT_FOUND);
  CHECK(4, CreateFileA(path, GENERIC_READ, 0, NULL, OPEN_EXISTING, 0, NULL) ==
               INVALID_HANDLE_VALUE && GetLastError() == ERROR_FILE_NOT_FOUND);
  HANDLE file = CreateFileA(path, GENERIC_READ | GENERIC_WRITE, 0, NULL, CREATE_NEW, 0, NULL);
  CHECK(5, file != INVALID_HANDLE_VALUE && GetLastError() == 0);
  CHECK(6, CreateFileA(path, GENERIC_READ, 0, NULL, CREATE_NEW, 0, NULL) ==
               INVALID_HANDLE_VALUE && GetLastError() == ERROR_FILE_EXISTS);
  CHECK(7, WriteFile(file, "hello, file", 11, &done, NULL) && done == 11);
  CHECK(8, GetFileSize(file, NULL) == 11 && GetFileType(file) == FILE_TYPE_DISK);
  CHECK(9, SetFilePointer(file, 7, NULL, FILE_BEGIN) == 7);
  CHECK(10, ReadFile(file, back, 16, &done, NULL) && done == 4 && !memcmp(back, "file", 4));
  CHECK(11, ReadFile(file, back, 16, &done, NULL) && done == 0);
  LARGE_INTEGER none = {0}, where;
  CHECK(12, SetFilePointerEx(file, none, &where, FILE_END) && where.QuadPart == 11);
  CHECK(13, CloseHandle(file) && (GetFileAttributesA(path) & FILE_ATTRIBUTE_DIRECTORY) == 0);
  file = CreateFileA(path, GENERIC_WRITE, 0, NULL, OPEN_ALWAYS, 0, NULL);
  CHECK(14, file != INVALID_HANDLE_VALUE && GetLastError() == ERROR_ALREADY_EXISTS);
  CloseHandle(file);
  CHECK(15, DeleteFileA(path) && !DeleteFileA(path) && GetLastError() == ERROR_FILE_NOT_FOUND);
  CHECK(16, GetWindowsDirectoryA(back, 32) > 3 && back[1] == ':' &&
                (GetFileAttributesA(back) & FILE_ATTRIBUTE_DIRECTORY));

  /* A key that is not there, then made, with a value stored and read back. */
  HKEY key;
  DWORD kind = 0, size = 0, made = 0;
  CHECK(17, RegOpenKeyExA(HKEY_CURRENT_USER, "Software\\OuroFixtureNotThere", 0, KEY_READ,
                          &key) == ERROR_FILE_NOT_FOUND);
  CHECK(18, RegCreateKeyExA(HKEY_CURRENT_USER, "Software\\OuroFixture", 0, NULL, 0,
                            KEY_ALL_ACCESS, NULL, &key, &made) == ERROR_SUCCESS);
  CHECK(19, RegQueryValueExA(key, "greeting", NULL, NULL, NULL, NULL) == ERROR_FILE_NOT_FOUND);
  CHECK(20, RegSetValueExA(key, "greeting", 0, REG_SZ, (const BYTE *)"hello", 6) ==
                ERROR_SUCCESS);
  CHECK(21, RegQueryValueExA(key, "greeting", NULL, &kind, NULL, &size) == ERROR_SUCCESS &&
                kind == REG_SZ && size == 6);
  size = 2;
  CHECK(22, RegQueryValueExA(key, "greeting", NULL, NULL, (BYTE *)back, &size) ==
                ERROR_MORE_DATA && size == 6);
  size = sizeof back;
  CHECK(23, RegQueryValueExA(key, "greeting", NULL, NULL, (BYTE *)back, &size) ==
                ERROR_SUCCESS && !strcmp(back, "hello"));
  CHECK(24, RegDeleteValueA(key, "greeting") == ERROR_SUCCESS && RegCloseKey(key) == 0);

  /* What every Windows machine holds: the name of the system. */
  CHECK(25, RegOpenKeyExA(HKEY_LOCAL_MACHINE, "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion",
                          0, KEY_READ, &key) == ERROR_SUCCESS);
  size = sizeof back;
  CHECK(26, RegQueryValueExA(key, "CurrentBuild", NULL, &kind, (BYTE *)back, &size) ==
                ERROR_SUCCESS && kind == REG_SZ && size > 4);
  RegCloseKey(key);
  return 0;
}
