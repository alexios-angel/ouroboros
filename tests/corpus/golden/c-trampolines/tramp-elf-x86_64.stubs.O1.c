/* Left out as start-up code the C library and the linker add: _init, FUN_00401020,
   FUN_00401030, entry, _dl_relocate_static_pie, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

extern int __printf_chk(int flag, const char *format, ...);
uint64_t ring_b(void);
uint32_t triple(uint32_t param_1);

uint8_t landing[16];

uint32_t slot_triple(uint32_t param_1)
{
    uint32_t local_1;

    local_1 = triple(param_1);
    return local_1;
}

uint32_t shift_stub(uint32_t param_1)
{
    uint32_t local_1;

    local_1 = triple(param_1 + 1);
    return local_1;
}

uint64_t ring_a(void)
{
    uint64_t local_1;

    local_1 = ring_b();
    return local_1;
}

uint64_t ring_b(void)
{
    uint64_t local_1;

    local_1 = ring_a();
    return local_1;
}

uint64_t detoured(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))landing)();
    return local_1;
}

uint32_t triple(uint32_t param_1)
{
    return param_1 * 3 + 1;
}

uint32_t square(uint32_t param_1)
{
    return param_1 * param_1;
}

int main(int param_1)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint64_t local_9;
    uint64_t local_10;
    uint32_t local_11;

    local_1 = slot_triple(param_1);
    local_2 = square(param_1);
    local_3 = triple(param_1);
    local_4 = triple(param_1);
    local_5 = triple(param_1);
    local_6 = shift_stub(param_1);
    local_7 = local_4 + local_5 + local_6 + (local_1 + local_2 + local_3);
    if (100 < param_1) {
        local_8 = ring_a();
        local_9 = ring_b();
        local_10 = detoured();
        local_11 = local_7 + ((uint32_t)local_8 + (uint32_t)local_9 + (uint32_t)local_10);
    } else {
        local_11 = local_7;
    }
    __printf_chk(2, "%d\n", (uint64_t)local_11);
    return 0;
}
