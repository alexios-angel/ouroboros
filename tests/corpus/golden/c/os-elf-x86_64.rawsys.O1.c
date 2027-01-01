/* Left out as start-up code the C library and the linker add: _init, FUN_00101020, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <unistd.h>

uint64_t say(uint64_t param_1, uint64_t param_2)
{
    uint64_t local_1;

    local_1 = write(1, (void *)param_1, param_2);
    return local_1;
}

uint64_t my_pid(void)
{
    uint64_t local_1;

    local_1 = getpid();
    return local_1;
}

uint64_t no_such_service(void)
{
    uint64_t local_1;

    local_1 = syscall(499);
    return local_1;
}

uint64_t thread_block(void)
{
    return (uint64_t)__builtin_thread_pointer();
}

int main(void)
{
    int64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    say((uint64_t)"hello\n", 6);
    local_1 = my_pid();
    local_2 = no_such_service();
    local_3 = thread_block();
    return (uint32_t)(0 < local_1) + (uint32_t)(local_2 >> 63) + 1 - (uint32_t)(local_3 == 0);
}
