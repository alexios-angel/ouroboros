/* Finds a function of a loaded library by reading the library's export table
   in memory, as a debugger or a diagnostic tool does, calls it, and checks the
   answer against the same function called the ordinary way. Exits with the
   number of the first step that failed (0 when all hold). Harmless. */
#include <string.h>
#include <windows.h>

typedef DWORD(WINAPI *get_id)(void);

int main(void) {
  BYTE *base = (BYTE *)GetModuleHandleA("kernel32.dll");
  if (!base)
    return 1;
  IMAGE_DOS_HEADER *dos = (IMAGE_DOS_HEADER *)base;
  if (dos->e_magic != IMAGE_DOS_SIGNATURE)
    return 2;
  IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
  if (nt->Signature != IMAGE_NT_SIGNATURE)
    return 3;
  DWORD at = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXPORT].VirtualAddress;
  if (!at)
    return 4;
  IMAGE_EXPORT_DIRECTORY *exports = (IMAGE_EXPORT_DIRECTORY *)(base + at);
  DWORD *names = (DWORD *)(base + exports->AddressOfNames);
  WORD *ordinals = (WORD *)(base + exports->AddressOfNameOrdinals);
  DWORD *functions = (DWORD *)(base + exports->AddressOfFunctions);
  for (DWORD i = 0; i < exports->NumberOfNames; i++)
    if (!strcmp((char *)base + names[i], "GetCurrentProcessId")) {
      get_id found = (get_id)(base + functions[ordinals[i]]);
      return found() == GetCurrentProcessId() ? 0 : 5;
    }
  return 6;
}
