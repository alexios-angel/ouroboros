/* Reaches the Linux kernel without the C library, once per feature:
   a raw write, a raw getpid, a service number nobody has (the kernel answers
   "no such call"), and a read of the thread block's own address. Harmless. */

static long raw3(long number, long a, long b, long c) {
#if defined(__x86_64__)
    long result;
    __asm__ volatile("syscall" : "=a"(result) : "a"(number), "D"(a), "S"(b), "d"(c)
                     : "rcx", "r11", "memory");
    return result;
#else
    register long x8 __asm__("x8") = number;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory");
    return x0;
#endif
}

#if defined(__x86_64__)
#define WRITE 1
#define GETPID 39
#else
#define WRITE 64
#define GETPID 172
#endif

__attribute__((noinline)) long say(const char *text, long length) {
    return raw3(WRITE, 1, (long)text, length);
}

__attribute__((noinline)) long my_pid(void) { return raw3(GETPID, 0, 0, 0); }

__attribute__((noinline)) long no_such_service(void) { return raw3(0x1f3, 0, 0, 0); }

__attribute__((noinline)) void *thread_block(void) {
#if defined(__x86_64__)
    void *self;
    __asm__("mov %%fs:0, %0" : "=r"(self));
    return self;
#else
    void *self;
    __asm__("mrs %0, tpidr_el0" : "=r"(self));
    return self;
#endif
}

int main(void) {
    say("hello\n", 6);
    return (my_pid() > 0) + (no_such_service() < 0) + (thread_block() != 0);
}
