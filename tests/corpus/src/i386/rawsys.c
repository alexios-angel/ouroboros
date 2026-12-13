/* A freestanding 32-bit x86 program that asks the kernel directly, with
   `int 0x80`, the way a statically linked 32-bit program does: a write, a
   getpid and an exit. Built to be read, never run. */
static int kernel(int number, int a, int b, int c)
{
    int result;
    __asm__ volatile("int $0x80" : "=a"(result) : "a"(number), "b"(a), "c"(b), "d"(c) : "memory");
    return result;
}

void _start(void)
{
    kernel(4, 1, (int)"hello\n", 6);
    int pid = kernel(20, 0, 0, 0);
    kernel(1, pid & 1, 0, 0);
    for (;;)
        ;
}
