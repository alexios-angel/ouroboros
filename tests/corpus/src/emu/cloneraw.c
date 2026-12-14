/* A thread made by the kernel's own call, with no C library: it adds to a
   number, sets a word and wakes the first thread, which waits on that word.
   Exits 0 when the number is right. Harmless. x86-64 Linux only. */
static volatile int flag, total;
static char stack[16384];

long call(long number, long a, long b, long c);
long spawn(long flags, void *stack_top);
__asm__(".text\n"
        "call:\n mov %rdi,%rax\n mov %rsi,%rdi\n mov %rdx,%rsi\n mov %rcx,%rdx\n"
        " xor %r10d,%r10d\n syscall\n ret\n"
        /* clone: the new thread comes back with 0 on its own stack and never returns. */
        "spawn:\n mov $56,%eax\n xor %edx,%edx\n xor %r10d,%r10d\n xor %r8d,%r8d\n syscall\n"
        " test %rax,%rax\n jnz 1f\n call worker\n xor %edi,%edi\n mov $60,%eax\n syscall\n"
        "1: ret\n");

void worker(void) {
  total += 5;
  flag = 1;
  call(202, (long)&flag, 1, 1); /* futex wake */
}

void _start(void) {
  /* Shared memory, files, handlers, and one thread group. */
  long made = spawn(0x10f00, stack + sizeof stack);
  while (!flag)
    call(202, (long)&flag, 0, 0); /* futex wait while the word is 0 */
  call(231, made > 0 && total == 5 ? 0 : 1, 0, 0); /* exit_group */
}
