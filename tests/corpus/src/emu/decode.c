/* Keeps a line of text XOR-encoded, decodes it into a buffer on the stack and
   writes it out, as a program that hides its strings would. Harmless: the text
   is a greeting. Built with no C library, for the emulator's tests. */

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

#if defined(__x86_64__)
#define WRITE 1
#define EXIT 60
#else
#define WRITE 4
#define EXIT 1
#endif

#define KEY 0x5a
/* "hello from the table\n", each byte XORed with KEY and the byte before it in the plain text. */
static const unsigned char hidden[] = {
    0x32, 0x57, 0x53, 0x5a, 0x59, 0x15, 0x1c, 0x4e, 0x47, 0x58, 0x17,
    0x0e, 0x46, 0x57, 0x1f, 0x0e, 0x4f, 0x59, 0x54, 0x53, 0x35,
};

void _start(void) {
    volatile unsigned char text[sizeof hidden];
    unsigned char before = 0;
    for (unsigned i = 0; i < sizeof hidden; i++) {
        text[i] = hidden[i] ^ KEY ^ before;
        before = text[i];
    }
    raw3(WRITE, 1, (long)text, sizeof hidden);
    raw3(EXIT, 0, 0, 0);
}
