/* Opens a socket and connects it to an address kept for documentation
   (192.0.2.1, port 80), asking the kernel directly, says whether the kernel
   said yes, and exits. Harmless: it sends nothing. Built with no C library,
   for the emulator's tests; there the kernel's answers are a model's. */

static long raw3(long number, long a, long b, long c) {
    long result;
#if defined(__x86_64__)
    __asm__ volatile("syscall" : "=a"(result) : "a"(number), "D"(a), "S"(b), "d"(c)
                     : "rcx", "r11", "memory");
#else
    __asm__ volatile("int $0x80" : "=a"(result) : "a"(number), "b"(a), "c"(b), "d"(c) : "memory");
#endif
    return result;
}

struct address {
    unsigned short family;
    unsigned short port;
    unsigned char ip[4];
    char zero[8];
};

#if defined(__x86_64__)
#define WRITE 1
#define EXIT 60
#else
#define WRITE 4
#define EXIT 1
#endif

void _start(void) {
    /* Family 2 is IPv4; the port's two bytes are stored big end first. */
    volatile struct address where = {2, 0x5000, {192, 0, 2, 1}, {0}};
#if defined(__x86_64__)
    long socket = raw3(41, 2, 1, 0);
    long refused = raw3(42, socket, (long)&where, sizeof where);
#else
    /* 32-bit x86 makes every socket call through one service: which call, and its arguments. */
    volatile long made[3] = {2, 1, 0};
    long socket = raw3(102, 1, (long)made, 0);
    volatile long joined[3] = {socket, (long)&where, sizeof where};
    long refused = raw3(102, 3, (long)joined, 0);
#endif
    if (refused)
        raw3(WRITE, 1, (long)"nobody answered\n", 16);
    else
        raw3(WRITE, 1, (long)"connected\n", 10);
    raw3(EXIT, 0, 0, 0);
}
