/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define max(a, b) \
    ({ __typeof__(a) _a = (a); __typeof__(b) _b = (b); _a > _b ? _a : _b; })

#define swap(a, b) \
    do { __typeof__(a) _a = (a); (a) = (b); (b) = _a; } while (0)

struct s_5a9427 {
    uint32_t field_0;
    uint32_t field_4;
};

uint64_t total_name_length(uint64_t *param_1, int32_t param_2);
uint64_t reverse(uint64_t param_1);
uint64_t apply(int32_t param_1, uint32_t param_2, uint32_t param_3);
uint64_t max_of(uint32_t *param_1, int32_t param_2);

uint64_t points[8] = {
    0x200000001, (uint64_t)"a", 0x400000003, (uint64_t)"bb", 0x600000005, (uint64_t)"ccc",
    0x800000007, (uint64_t)"dddd"
};
uint32_t counter;

int main(int argc)
{
    uint8_t frame_68[40] = "ouroboros";
    uint32_t frame_88[8] = {3, 9, 2, 7, 11, 4};

    reverse((uint64_t)frame_68);
    uint32_t local_1 = counter;
    uint32_t local_2 = apply(argc, 6, 7);
    uint64_t local_3 = (uint64_t)(argc & 0x3) << 4;
    uint64_t local_4 = total_name_length(points, 4);
    printf("%s %d %zu %d %d %d\n", frame_68, *(uint32_t *)(local_3 + (uint64_t)points) * *(uint32_t *)points + ((uint32_t *)points)[1] * *(uint32_t *)(local_3 + ((uint64_t)points + 4)), local_4, local_2, (uint32_t)max_of(frame_88, 6), local_1);
    return 0;
}

uint32_t add(uint64_t param_1, uint64_t param_2)
{
    return param_1 + param_2;
}

uint32_t sub(uint32_t param_1, uint32_t param_2)
{
    return param_1 - param_2;
}

uint32_t mul(uint32_t param_1, uint32_t param_2)
{
    return param_1 * param_2;
}

uint32_t dot(struct s_5a9427 *param_1, struct s_5a9427 *param_2)
{
    return param_1->field_0 * param_2->field_0 + param_1->field_4 * param_2->field_4;
}

uint64_t total_name_length(uint64_t *param_1, int32_t param_2)
{
    if (param_2 <= 0) return 0;
    uint64_t local_2 = 0;
    for (int64_t i = 0; i < param_2; i++) {
        local_2 += strlen((const char *)param_1[i * 2 + 1]);
    }
    return local_2;
}

uint64_t reverse(uint64_t param_1)
{
    uint64_t local_1 = strlen((const char *)param_1);
    uint64_t local_2 = local_1 >> 1;
    if (local_2 == 0) return local_1;
    uint64_t local_3 = param_1 - 1 + local_1;
    for (uint64_t i = 0; i < local_2; i++) {
        swap(*(uint8_t *)(param_1 + i), *(uint8_t *)(local_3 - i));
    }
    local_3 -= local_2;
    return local_3;
}

uint64_t apply(int32_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint64_t frame_28[3] = {(uint64_t)add, (uint64_t)sub, (uint64_t)mul};

    counter++;
    return ((uint64_t (*)(uint64_t, uint64_t))frame_28[param_1 % 3])((uint64_t)param_2, (uint64_t)param_3);
}

uint64_t max_of(uint32_t *param_1, int32_t param_2)
{
    int32_t local_1 = *param_1;
    uint64_t local_2;
    bool local_3;
    uint64_t local_9;
    if (param_2 <= 1) {
        local_2 = (uint32_t)local_1;
        local_3 = false;
    } else {
        uint32_t *local_4 = param_1 + 2;
        uint32_t *local_5 = local_4 + (uint64_t)(uint32_t)(param_2 - 2);
        uint32_t local_6;
        bool local_7;
        if (((param_2 * 4 - 4) & 0x4) == 0) {
            local_6 = local_1;
            local_4 = param_1 + 1;
            local_7 = false;
        } else {
            local_9 = (uint64_t)(uint32_t)max((int32_t)param_1[1], local_1);
            if (local_4 == local_5) {
                local_7 = true;
            } else {
                local_6 = local_9;
                local_7 = false;
            }
        }
        if (local_7) {
            local_3 = true;
        } else {
            int32_t local_10 = local_6;
            while (1) {
                local_2 = (uint64_t)(uint32_t)max((int32_t)local_4[1], max((int32_t)*local_4, local_10));
                local_4 += 2;
                uint32_t local_14 = local_2;
                if (local_4 == local_5) break;
                local_10 = local_14;
            }
            local_3 = false;
        }
    }
    return local_3 ? local_9 : local_2;
}
