/* Asks the processor who made it, whether a hypervisor is under it and what
   time its counter shows, and prints what it was told, as a diagnostic tool
   would. Exits with the number of the first check that failed (0 when all
   hold). Harmless: it only reads. */
#include <cpuid.h>
#include <stdio.h>
#include <string.h>
#include <x86intrin.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

int main(void) {
  unsigned int a, b, c, d;
  char maker[13] = {0};
  CHECK(1, __get_cpuid(0, &a, &b, &c, &d) && a >= 1);
  memcpy(maker, &b, 4);
  memcpy(maker + 4, &d, 4);
  memcpy(maker + 8, &c, 4);
  CHECK(2, strlen(maker) == 12);
  CHECK(3, __get_cpuid(1, &a, &b, &c, &d));
  puts(c >> 31 ? "a hypervisor is under this program" : "no hypervisor");
  unsigned long long first = __rdtsc(), second = __rdtsc();
  CHECK(4, second > first);
  return 0;
}
