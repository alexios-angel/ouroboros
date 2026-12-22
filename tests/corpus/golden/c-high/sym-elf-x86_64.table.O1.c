/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int32_t say(uint64_t param_1, uint32_t param_2)
{
    return printf("%s %u\n", param_1, param_2);
}

uint64_t masked(uint32_t param_1)
{
    switch (param_1 & 0x7) {
    case 0:
        return say((uint64_t)"zero", param_1);
    case 1:
        return say((uint64_t)"one", param_1 + 1);
    case 2:
        return say((uint64_t)"two", param_1 + param_1);
    case 3:
        return say((uint64_t)"three", param_1 - 3);
    case 4:
        return say((uint64_t)"four", param_1 ^ 0x4);
    case 5:
        return say((uint64_t)"five", param_1 / 5);
    case 6:
        return say((uint64_t)"six", param_1 << 6);
    default:
        return say((uint64_t)"seven", param_1 % 7);
    }
}

int main(int argc, char **argv)
{
    uint32_t local_1;

    if (argc > 1) {
        local_1 = atoi(argv[1]);
    } else {
        local_1 = 0;
    }
    masked(local_1);
    return 0;
}
