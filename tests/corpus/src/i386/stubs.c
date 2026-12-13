/* A freestanding 32-bit x86 program with two import stubs and one call of a
   function that is not there.

   The linker says each import stub is 4 bytes long; they are 16. A weak
   function that nothing defines is at address 0, so the call of it, which
   the test above it keeps from ever happening, goes where the file maps
   nothing. Built to be read, never run. */
int helper(int);
int other(int);
void absent(void) __attribute__((weak));

void _start(void)
{
    volatile int total = helper(1) + other(2);
    if (absent)
        absent();
    for (;;)
        total += 1;
}
