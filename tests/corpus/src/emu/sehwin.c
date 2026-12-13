/* Raises three exceptions and catches each with a structured handler: one by
   asking for it, one with a breakpoint instruction, one by storing through a
   null pointer. Harmless; it prints
   what its filter saw. */
#include <excpt.h>
#include <stdio.h>
#include <windows.h>

static volatile unsigned long seen;

long CALLBACK filter(EXCEPTION_POINTERS *raised) {
  seen = raised->ExceptionRecord->ExceptionCode;
  return seen == 0xE0000001 || seen == EXCEPTION_ACCESS_VIOLATION ||
                 seen == EXCEPTION_BREAKPOINT
             ? EXCEPTION_EXECUTE_HANDLER
             : EXCEPTION_CONTINUE_SEARCH;
}

/* What raises is a function of its own, so that the guarded block is one call
   the compiler cannot move out of the guarded range. */
__attribute__((noinline)) static void raiser(int ask) {
  if (ask == 1)
    RaiseException(0xE0000001, 0, 0, NULL);
  else if (ask == 2)
    __asm__("int3");
  else
    *(volatile int *)0 = 1;
}

/* The assembler labels the guarded block by fixed names, so there is one in the file. */
__attribute__((noinline)) static void guarded(int ask) {
  __try1(filter) {
    raiser(ask);
    puts("not reached");
  }
  __except1 {}
}

int main(void) {
  guarded(1);
  puts(seen == 0xE0000001 ? "caught what was raised" : "missed it");
  seen = 0;
  guarded(2);
  puts(seen == EXCEPTION_BREAKPOINT ? "caught the breakpoint" : "missed it");
  seen = 0;
  guarded(0);
  puts(seen == EXCEPTION_ACCESS_VIOLATION ? "caught the bad store" : "missed it");
  return 0;
}
