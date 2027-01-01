/* Left out as start-up code the C library and the linker add: _init, FUN_00101020, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <unistd.h>

uint64_t say(uint64_t param_1, uint64_t param_2)
{
    return write(1, (const void *)param_1, param_2);
}

uint64_t my_pid(void)
{
    return getpid();
}

uint64_t no_such_service(void)
{
    return syscall(499);
}

uint64_t thread_block(void)
{
    return (uint64_t)__builtin_thread_pointer();
}

int main(void)
{
    say((uint64_t)"hello\n", 6);
    int64_t local_1 = my_pid();
    uint64_t local_2 = no_such_service();
    return (uint32_t)(local_1 > 0) + (uint32_t)(local_2 >> 63) + 1 - (uint32_t)(thread_block() == 0);
}
