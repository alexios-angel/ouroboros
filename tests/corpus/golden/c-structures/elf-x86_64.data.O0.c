/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

uint64_t points[8] = {
    0x200000001, (uint64_t)"a", 0x400000003, (uint64_t)"bb", 0x600000005, (uint64_t)"ccc",
    0x800000007, (uint64_t)"dddd"
};
uint32_t counter;

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_2->field_4 * param_1->field_4 + param_1->field_0 * param_2->field_0;
}

uint64_t total_name_length(uint64_t param_1, int32_t param_2)
{
    int32_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = 0;
    local_2 = 0;
    while (local_1 < param_2) {
        local_3 = strlen((char *)*(uint64_t *)(param_1 + ((uint64_t)local_1 << 4) + 8));
        local_1++;
        local_2 += local_3;
    }
    return local_2;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint64_t local_6;

    local_1 = strlen((char *)param_1);
    local_2 = 0;
    while (1) {
        local_3 = local_1 >> 1;
        if (local_2 >= local_3) break;
        local_4 = local_2 + param_1;
        local_5 = *(uint8_t *)local_4;
        local_6 = param_1 + (local_1 - local_2 - 1);
        *(uint8_t *)local_4 = *(uint8_t *)local_6;
        *(uint8_t *)local_6 = local_5;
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
    uint32_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    frame_28[0] = (uint64_t)add;
    frame_28[1] = (uint64_t)sub;
    frame_28[2] = (uint64_t)mul;
    counter = counter + 1;
    local_1 = (uint32_t)(((uint64_t)param_1 * 0x55555556) >> 32) - (uint32_t)(param_1 >> 31);
    local_2 = frame_28[(uint64_t)(int32_t)(param_1 - (local_1 + local_1 + local_1))];
    local_3 = ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))local_2)((uint64_t)param_2, (uint64_t)param_3, (uint64_t)param_3, local_2);
    return local_3;
}

uint32_t max_of(uint64_t param_1, int32_t param_2)
{
    int32_t local_1;
    int32_t local_2;

    local_1 = *(uint32_t *)param_1;
    for (local_2 = 1; local_2 < param_2; local_2++) {
        if ((int32_t)((uint32_t *)param_1)[local_2] > local_1) {
            local_1 = ((uint32_t *)param_1)[local_2];
        }
    }
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint64_t frame_58[5];
    uint32_t frame_78[8];
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint32_t local_5;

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
    reverse((uint64_t)frame_58);
    local_1 = counter;
    local_2 = max_of((uint64_t)frame_78, 6);
    local_3 = apply(param_1, 6, 7);
    local_4 = total_name_length((uint64_t)points, 4);
    local_5 = dot((struct s_5a9427 *)points, (struct s_5a9427 *)(((uint64_t)(int32_t)(param_1 & 0x3) << 4) + (uint64_t)points));
    printf("%s %d %zu %d %d %d\n", frame_58, (uint64_t)local_5, local_4, (uint64_t)(uint32_t)local_3, (uint64_t)local_2, local_1);
    return 0;
}
