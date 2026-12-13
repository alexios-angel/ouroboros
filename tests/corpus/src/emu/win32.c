/* A 32-bit Windows program: asks two ways whether a debugger is attached,
   finds a library by name, and says what it was told. Harmless. */
#include <intrin.h>
#include <stdio.h>
#include <windows.h>

int main(void) {
  unsigned char flag = *((unsigned char *)__readfsdword(0x30) + 2);
  int asked = IsDebuggerPresent();
  HMODULE found = GetModuleHandleA("kernel32.dll");
  puts(flag || asked ? "a debugger is attached" : "no debugger");
  return found != 0 ? 0 : 1;
}
