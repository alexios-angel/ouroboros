/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

struct s_ababa3 {
    uint8_t pad_0[8];
    uint64_t field_8;
};

uint8_t points[64] = {
    1, 0, 0, 0, 2, 0, 0, 0, 4, 32, 16, 0, 0, 0, 0, 0, 3, 0, 0, 0, 4, 0, 0, 0, 6, 32, 16, 0, 0,
    0, 0, 0, 5, 0, 0, 0, 6, 0, 0, 0, 9, 32, 16, 0, 0, 0, 0, 0, 7, 0, 0, 0, 8, 0, 0, 0, 13, 32,
    16
};
uint32_t counter;

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_2->field_4 * param_1->field_4 + param_1->field_0 * param_2->field_0;
}

uint64_t total_name_length(struct s_ababa3 *param_1, int32_t param_2)
{
    uint64_t local_2 = 0;
    for (int32_t local_1 = 0; local_1 < param_2; local_1++) {
        local_2 += strlen((const char *)param_1[local_1].field_8);
    }
    return local_2;
}

uint64_t reverse(uint8_t *param_1)
{
    uint64_t local_1 = strlen(param_1);
    uint64_t local_2 = 0;
    uint64_t local_3;
    while (1) {
        local_3 = local_1 >> 1;
        if (local_2 >= local_3) break;
        uint8_t *local_4 = param_1 + local_2;
        uint8_t local_5 = *local_4;
        uint8_t *local_6 = param_1 + (local_1 - local_2 - 1);
        *local_4 = *local_6;
        *local_6 = local_5;
        local_2++;
    }
    return local_3;
}

uint32_t add(uint32_t param_1, uint32_t param_2)
{
    return param_2 + param_1;
}

uint32_t sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mul(uint32_t param_1, uint32_t param_2)
{
    return param_1 * param_2;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint64_t frame_28[3];

    frame_28[0] = (uint64_t)add;
    frame_28[1] = (uint64_t)sub;
    frame_28[2] = (uint64_t)mul;
    counter++;
    uint64_t local_1 = frame_28[param_1 % 3];
    return ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))local_1)((uint64_t)param_2, (uint64_t)param_3, (uint64_t)param_3, local_1);
}

uint32_t max_of(uint32_t *param_1, int32_t param_2)
{
    int32_t local_1 = *param_1;
    for (int32_t local_2 = 1; local_2 < param_2; local_2++) {
        if ((int32_t)param_1[local_2] > local_1) {
            local_1 = param_1[local_2];
        }
    }
    return local_1;
}

int main(int argc, char **argv)
{
    uint64_t frame_58[5];
    uint32_t frame_78[8];

    frame_58[0] = 0x6f726f626f72756f;
    frame_58[1] = 115;
    frame_58[2] = 0;
    frame_58[3] = 0;
    frame_78[0] = 3;
    frame_78[1] = 9;
    frame_78[2] = 2;
    frame_78[3] = 7;
    frame_78[4] = 11;
    frame_78[5] = 4;
    reverse((uint8_t *)frame_58);
    uint32_t local_1 = counter;
    uint32_t local_2 = max_of(frame_78, 6);
    uint32_t local_3 = apply(argc, 6, 7);
    uint64_t local_4 = total_name_length((struct s_ababa3 *)points, 4);
    printf("%s %d %zu %d %d %d\n", frame_58, dot((struct s_5a9427 *)points, (struct s_5a9427 *)(((int64_t)(int32_t)(argc & 0x3) << 4) + (uint64_t)points)), local_4, local_3, local_2, local_1);
    return 0;
}
