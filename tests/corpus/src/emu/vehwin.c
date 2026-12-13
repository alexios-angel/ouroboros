/* Adds a handler that is asked about every exception, then runs a breakpoint
   instruction. The handler steps over the breakpoint by changing the context
   and leaves a number in a register, as a program does that uses exceptions
   to decide where it goes next. Exits with the number of the first check that
   failed (0 when all hold). Harmless: it only changes its own registers. */
#include <stdio.h>
#include <windows.h>

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static volatile int seen;

static LONG CALLBACK stepper(EXCEPTION_POINTERS *raised) {
  if (raised->ExceptionRecord->ExceptionCode != EXCEPTION_BREAKPOINT)
    return EXCEPTION_CONTINUE_SEARCH;
  seen++;
  raised->ContextRecord->Rip += 1;
  raised->ContextRecord->Rax = 0x55;
  return EXCEPTION_CONTINUE_EXECUTION;
}

__attribute__((noinline)) static unsigned long long stopped(void) {
  unsigned long long left = 0;
  __asm__ volatile("int3" : "+a"(left));
  return left;
}

int main(void) {
  void *added = AddVectoredExceptionHandler(1, stepper);
  CHECK(1, added != NULL);
  CHECK(2, stopped() == 0x55 && seen == 1);
  CHECK(3, RemoveVectoredExceptionHandler(added) && !RemoveVectoredExceptionHandler(added));
  puts("the handler stepped over the breakpoint");
  return 0;
}
