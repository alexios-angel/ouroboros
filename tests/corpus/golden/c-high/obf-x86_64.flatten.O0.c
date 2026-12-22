/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
{
    while (param_2 != 0) {
        uint32_t local_1 = param_1 % param_2;
        param_1 = param_2;
        param_2 = local_1;
    }
    return param_1;
}

uint32_t flat_gcd(uint32_t param_1, uint32_t param_2)
{
    bool local_1;
    uint32_t local_2;
    uint32_t local_3;

    do {
        local_1 = param_2 == 0;
        if (!local_1) {
            local_2 = param_1 % param_2;
        }
        local_3 = param_1;
        param_1 = param_2;
        param_2 = local_2;
    } while (!local_1);
    return local_3;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint32_t flat_steps(uint32_t param_1)
{
    return (param_1 + 1) * 3 - 7;
}

int main(int argc, char **argv)
{
    uint32_t local_1;

    if (argc <= 1) {
        local_1 = 48;
    } else {
        local_1 = atoi(argv[1]);
    }
    uint32_t local_2 = argc * 36;
    printf("%u %u %d %d\n", plain_gcd(local_1, local_2), flat_gcd(local_1, local_2), plain_steps(local_1), flat_steps(local_1));
    return 0;
}
