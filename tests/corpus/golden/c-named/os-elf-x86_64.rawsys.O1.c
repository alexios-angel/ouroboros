/* Left out as start-up code the C library and the linker add: _init, FUN_00101020, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <unistd.h>

/* Writes text to standard output with a raw write system call. */
uint64_t say(uint64_t text, uint64_t length)
{
    uint64_t written;

    written = write(1, (void *)text, length);
    return written;
}

/* Asks the kernel for the process id directly. */
uint64_t my_pid(void)
{
    uint64_t pid;

    pid = getpid();
    return pid;
}

/* Asks for a service number the kernel does not have. */
uint64_t no_such_service(void)
{
    uint64_t answer;

    answer = syscall(499);
    return answer;
}

uint64_t thread_block(void)
{
    return (uint64_t)__builtin_thread_pointer();
}

int main(void)
{
    int64_t pid;
    uint64_t answer;
    uint64_t local_3;

    say((uint64_t)"hello\n", 6);
    pid = my_pid();
    answer = no_such_service();
    local_3 = thread_block();
    return (uint32_t)(0 < pid) + (uint32_t)(answer >> 63) + 1 - (uint32_t)(local_3 == 0);
}
