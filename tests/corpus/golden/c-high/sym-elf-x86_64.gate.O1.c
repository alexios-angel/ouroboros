/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint8_t gate(uint32_t param_1, uint32_t param_2)
{
    bool local_1;
    bool local_2;

    if (param_1 * 3 + param_2 != 1000) {
        local_1 = false;
    } else if (param_2 < param_1) {
        local_2 = (param_1 ^ param_2) == 328;
        local_1 = true;
    } else {
        local_1 = false;
    }
    return local_1 && local_2;
}

uint32_t low_bits(uint32_t param_1)
{
    uint32_t local_1 = 0;
    uint32_t local_2 = 0;
    while (1) {
        local_2 += 1 - (uint32_t)(((param_1 >> ((uint8_t)local_1 & 0x1f)) & 0x1) == 0);
        uint32_t local_3 = local_1 + 1;
        if (local_1 == 7) break;
        local_1 = local_3;
    }
    return local_2;
}

uint64_t never(uint32_t param_1)
{
    if (((uint8_t)param_1 & 0x1) == 0) return 2;
    return ((param_1 * param_1) & 0x3) != 1 ? 99 : 3;
}

int main(int argc, char **argv)
{
    uint32_t local_2;
    uint32_t local_3;

    if (argc > 1) {
        uint32_t local_1 = atoi(argv[1]);
        if (argc <= 2) {
            local_2 = 0;
        } else {
            local_2 = atoi(argv[2]);
        }
        local_3 = local_1;
    } else {
        local_3 = 0;
        local_2 = 0;
    }
    printf("%d %d %d\n", gate(local_3, local_2), low_bits(local_3), (uint32_t)never(local_3));
    return 0;
}
