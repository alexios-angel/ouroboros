/* Asks the macOS kernel directly, without the system library: its own task
   port and a piece of memory the Mach way, a line of output the BSD way, and
   one byte of the page the kernel shares with every process. Harmless. */
#if defined(__aarch64__)
#define SHARED 0xFFFFFC000UL
#define MACH(n) (-(long)(n))
#define BSD(n) ((long)(n))
static long service(long number, long a, long b, long c, long d) {
  register long x16 __asm__("x16") = number;
  register long x0 __asm__("x0") = a;
  register long x1 __asm__("x1") = b;
  register long x2 __asm__("x2") = c;
  register long x3 __asm__("x3") = d;
  __asm__ volatile("svc #0x80"
                   : "+r"(x0)
                   : "r"(x16), "r"(x1), "r"(x2), "r"(x3)
                   : "memory");
  return x0;
}
#else
#define SHARED 0x7FFFFFE00000UL
#define MACH(n) (0x1000000L | (n))
#define BSD(n) (0x2000000L | (n))
static long service(long number, long a, long b, long c, long d) {
  long result;
  register long r10 __asm__("r10") = d;
  __asm__ volatile("syscall"
                   : "=a"(result)
                   : "a"(number), "D"(a), "S"(b), "d"(c), "r"(r10)
                   : "rcx", "r11", "memory");
  return result;
}
#endif

int main(void) {
  long task = service(MACH(28), 0, 0, 0, 0);
  long address = 0;
  long failed = service(MACH(10), task, (long)&address, 0x4000, 1);
  char shared = *(volatile char *)SHARED;
  service(BSD(4), 1, (long)"asked the kernel\n", 17, 0);
  return task != 0 && address != 0 && failed == 0 && shared == 'c' ? 0 : 1;
}
