/* Left out as start-up code the C library and the linker add: _init, FUN_00401020, entry,
   _dl_relocate_static_pie, deregister_tm_clones, register_tm_clones, __do_global_dtors_aux,
   frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

extern int __printf_chk(int flag, const char *format, ...);

uint32_t twice(uint64_t param_1)
{
    return param_1 + param_1;
}

uint32_t apply(uint64_t param_1, uint32_t param_2)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(uint64_t))param_1)((uint64_t)param_2);
    return (uint32_t)local_1 + 1;
}

int main(int param_1)
{
    uint32_t local_1;

    local_1 = apply((uint64_t)twice, param_1);
    __printf_chk(2, "%d\n", (uint64_t)local_1);
    return 0;
}
