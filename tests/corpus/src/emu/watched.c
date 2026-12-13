/* Asks the kernel whether something is tracing it and says which, as a
   diagnostic would. Harmless: it prints one of two lines and exits. Built with
   no C library, for the emulator's tests of answering a check both ways. */

static long raw4(long number, long a, long b, long c, long d) {
    long result;
    register long r10 __asm__("r10") = d;
    __asm__ volatile("syscall" : "=a"(result) : "a"(number), "D"(a), "S"(b), "d"(c), "r"(r10)
                     : "rcx", "r11", "memory");
    return result;
}

#define WRITE 1
#define EXIT 60
#define PTRACE 101
#define PTRACE_TRACEME 0

void _start(void) {
    if (raw4(PTRACE, PTRACE_TRACEME, 0, 0, 0) < 0)
        raw4(WRITE, 1, (long)"someone is watching\n", 20, 0);
    else
        raw4(WRITE, 1, (long)"nobody is watching\n", 19, 0);
    raw4(EXIT, 0, 0, 0, 0);
}
