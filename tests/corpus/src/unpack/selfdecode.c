
static unsigned char CODE[16];

/* XOR-encoded machine code of a function that returns its argument plus 0x2a,
   so the bytes in the file are not the instructions that run. The key is 0x5a.
   x86-64: lea eax,[rdi+0x2a]; ret  =  8d 47 2a c3
   aarch64: add w0,w0,#0x2a; ret    =  00 a8 00 11 c0 03 5f d6
   This is what a packer does to hide code; it is tiny and harmless, and the
   tests never run it (calling writable data as code would fault on a real
   machine; ouro only emulates it). */
#if defined(__x86_64__)
static const unsigned char HIDDEN[] = {0xd7, 0x1d, 0x70, 0x99};
#elif defined(__aarch64__)
static const unsigned char HIDDEN[] = {0x5a, 0xf2, 0x5a, 0x4b, 0x9a, 0x59, 0x05, 0x8c};
#else
static const unsigned char HIDDEN[] = {0};
#endif

/* volatile so the compiler keeps the decode loop instead of folding it. */
static volatile unsigned char KEY = 0x5a;

typedef int (*fn)(int);

int main(int argc, char **argv) {
    unsigned i;
    for (i = 0; i < sizeof HIDDEN; i++)
        CODE[i] = HIDDEN[i] ^ KEY;
    (void)argv;
    return ((fn)CODE)(argc);
}
