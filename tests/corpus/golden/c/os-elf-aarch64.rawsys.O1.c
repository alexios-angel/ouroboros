/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010644. */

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
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;

    say((uint64_t)"hello\n", 6);
    local_1 = my_pid();
    local_2 = no_such_service();
    if (local_1 <= 0) {
        local_3 = local_2 >> 63;
    } else {
        local_3 = (uint32_t)(local_2 >> 63) + 1;
    }
    local_4 = thread_block();
    if (local_4 == 0) {
        local_5 = local_3;
    } else {
        local_5 = local_3 + 1;
    }
    return local_5;
}
