/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static inline uint32_t as_uint32(float from) { union { float from; uint32_t to; } both = { from }; return both.to; }

struct s_82ad38 {
    uint32_t field_0;
    uint8_t pad_4[4];
    uint64_t field_8;
};

struct s_e9f739 {
    uint8_t pad_0[8];
    uint64_t field_8;
    uint64_t field_10;
    uint32_t field_18;
};

uint8_t text_0[9] = "big";

void swapped(struct s_82ad38 *param_1, struct s_82ad38 *param_2)
{
    int32_t local_1 = param_2->field_0;
    param_2->field_0 = param_2->field_8;
    param_2->field_8 = local_1;
    param_1->field_0 = param_2->field_0;
    param_1->field_8 = param_2->field_8;
}

void filled(uint64_t param_1, uint32_t param_2)
{
    uint8_t frame_70[92];

    memset(frame_70, 0, 80);
    *(uint32_t *)frame_70 = param_2;
    *(uint32_t *)((uint64_t)frame_70 + 4) = param_2 + 1;
    *(uint32_t *)((uint64_t)frame_70 + 76) = param_2 * 2;
    memcpy((void *)((uint64_t)frame_70 + 80), text_0, 9);
    *(uint8_t *)((uint64_t)frame_70 + 80) += (uint8_t)param_2 & 0x1;
    memcpy((void *)param_1, frame_70, 92);
}

int32_t total(uint64_t param_1, uint32_t *param_2)
{
    int8_t local_1 = *(uint8_t *)(param_1 + 80);
    *(uint32_t *)param_1 += 1000;
    uint32_t local_2 = local_1;
    for (int32_t local_3 = 0; local_3 < 20; local_3++) {
        local_2 += ((uint32_t *)param_1)[local_3] - param_2[local_3];
    }
    return local_2;
}

uint64_t flagged(uint64_t param_1, int32_t param_2)
{
    *(uint32_t *)param_1 = (*(uint32_t *)param_1 & 0xfffffe07) | ((param_2 & 0x3f) << 3);
    *(uint64_t *)param_1 = (*(uint64_t *)param_1 & 0xfffe0000000001ff) | (((((*(uint64_t *)param_1 >> 9) & 0xffffffffff) + (int64_t)param_2) & 0xffffffffff) << 9);
    *(uint32_t *)param_1 = (*(uint32_t *)param_1 & 0xfffffff8) | (((*(uint32_t *)param_1 & 0x7) + 1) & 0x7);
    *(uint8_t *)(param_1 + 6) = (*(uint8_t *)(param_1 + 6) & 0xfd) | ((((uint32_t)((*(uint8_t *)(param_1 + 6) >> 1) & 0x1) | ((uint32_t)((int32_t)(*(uint32_t *)param_1 << 23) >> 26 > 3))) != 0) << 1);
    uint32_t local_1 = (uint32_t)((int32_t)(*(uint32_t *)param_1 << 23) >> 26) - 30;
    *(uint32_t *)param_1 = (*(uint32_t *)param_1 & 0xfffffe07) | ((local_1 & 0x3f) << 3);
    return ((*(uint64_t *)param_1 >> 9) & 0xffffffffff) * 100 + (int64_t)(int32_t)((*(uint32_t *)param_1 & 0x7) * 10) + (int64_t)((int32_t)(*(uint32_t *)param_1 << 23) >> 26) + (int64_t)((int32_t)(local_1 << 26) >> 26) + (uint64_t)((*(uint8_t *)(param_1 + 6) >> 1) & 0x1);
}

int32_t punned(float param_1)
{
    uint8_t frame_20[4];

    *(float *)frame_20 = param_1;
    *(uint16_t *)frame_20 = 7;
    return as_uint32(*(float *)frame_20) ^ ((int32_t)(int16_t)*(uint16_t *)((uint64_t)frame_20 + 2));
}

int32_t deepest(struct s_e9f739 *param_1)
{
    if (param_1 == 0) return 0;
    int32_t local_1 = deepest((struct s_e9f739 *)param_1->field_8);
    int32_t local_2 = deepest((struct s_e9f739 *)param_1->field_10);
    uint32_t local_3 = (local_2 < local_1 ? local_1 : local_2) + 1;
    param_1->field_18 = local_3;
    return local_3;
}

int64_t members(int32_t param_1)
{
    uint8_t frame_20[16];
    uint8_t frame_30[16];
    uint8_t frame_70[24];
    uint8_t frame_90[24];
    uint8_t frame_e0[72];
    uint8_t frame_f0[16];
    uint8_t frame_110[16];
    uint8_t frame_120[16];
    uint8_t frame_150[16];
    uint64_t frame_160[2];
    uint8_t frame_130[16];
    uint32_t frame_140[3];

    *(uint32_t *)frame_20 = param_1;
    *(uint64_t *)((uint64_t)frame_20 + 8) = 2;
    *(uint32_t *)frame_30 = 3;
    *(uint64_t *)((uint64_t)frame_30 + 8) = param_1;
    uint64_t local_1 = param_1 > 1 ? (uint64_t)frame_20 : (uint64_t)frame_30;
    *(uint32_t *)frame_70 = *(uint32_t *)frame_20;
    *(uint64_t *)((uint64_t)frame_70 + 8) = *(uint64_t *)((uint64_t)frame_20 + 8);
    *(uint8_t *)((uint64_t)frame_70 + 16) = 104;
    memset(frame_90, 0, 24);
    memset(frame_90, 0, 16);
    *(uint32_t *)frame_90 = 0;
    memset(frame_e0, 0, 72);
    *(uint32_t *)frame_e0 = 1;
    *(uint64_t *)((uint64_t)frame_e0 + 8) = 2;
    *(uint8_t *)((uint64_t)frame_e0 + 16) = 120;
    *(uint32_t *)((uint64_t)frame_e0 + 24) = *(uint32_t *)frame_70;
    *(uint64_t *)((uint64_t)frame_e0 + 32) = *(uint64_t *)((uint64_t)frame_70 + 8);
    *(uint8_t *)((uint64_t)frame_e0 + 40) = *(uint8_t *)((uint64_t)frame_70 + 16);
    uint64_t local_2 = (param_1 & 0x1) != 0 ? (uint64_t)frame_20 : (uint64_t)frame_30;
    *(uint32_t *)frame_f0 = *(uint32_t *)local_2;
    *(uint64_t *)((uint64_t)frame_f0 + 8) = *(uint64_t *)(local_2 + 8);
    *(uint32_t *)local_1 += 10;
    *(uint64_t *)(local_1 + 8) *= 2;
    *(uint32_t *)((uint64_t)frame_e0 + 48) = *(uint32_t *)((uint64_t)frame_e0 + 24);
    *(uint64_t *)((uint64_t)frame_e0 + 56) = *(uint64_t *)((uint64_t)frame_e0 + 32);
    *(uint8_t *)((uint64_t)frame_e0 + 64) = *(uint8_t *)((uint64_t)frame_e0 + 40);
    *(uint32_t *)frame_110 = *(uint32_t *)frame_30;
    *(uint64_t *)((uint64_t)frame_110 + 8) = *(uint64_t *)((uint64_t)frame_30 + 8);
    swapped((struct s_82ad38 *)frame_120, (struct s_82ad38 *)frame_110);
    *(uint32_t *)((uint64_t)frame_e0 + 48) = *(uint32_t *)frame_120;
    *(uint64_t *)((uint64_t)frame_e0 + 56) = *(uint64_t *)((uint64_t)frame_120 + 8);
    *(uint32_t *)frame_150 = *(uint32_t *)frame_20;
    *(uint64_t *)((uint64_t)frame_150 + 8) = *(uint64_t *)((uint64_t)frame_20 + 8);
    swapped((struct s_82ad38 *)frame_160, (struct s_82ad38 *)frame_150);
    uint64_t local_3 = frame_160[1];
    *(uint32_t *)frame_130 = param_1;
    *(uint64_t *)((uint64_t)frame_130 + 8) = 40;
    uint64_t local_4 = *(uint64_t *)((uint64_t)frame_130 + 8);
    frame_140[0] = 5;
    frame_140[1] = 6;
    frame_140[2] = 7;
    return local_3 + local_4 + (int64_t)(int32_t)frame_140[param_1 % 3] + (int64_t)(int32_t)*(uint32_t *)frame_f0 + *(uint64_t *)((uint64_t)frame_90 + 8) + (int64_t)(int32_t)(*(uint32_t *)((uint64_t)frame_e0 + 48) * 3) + (int64_t)(int8_t)*(uint8_t *)((uint64_t)frame_e0 + 40) + *(uint64_t *)((uint64_t)frame_e0 + 8) + 2 + *(uint64_t *)((uint64_t)frame_30 + 8);
}

int main(int argc, char **argv)
{
    uint8_t frame_40[32];
    uint8_t frame_60[32];
    uint8_t frame_80[32];
    uint8_t frame_90[8];
    uint8_t frame_150[92];
    uint8_t frame_f0[92];
    uint8_t frame_180[16];
    uint8_t frame_190[16];
    uint8_t frame_1a0[16];
    uint8_t frame_170[16];
    uint8_t frame_200[92];
    uint8_t frame_260[92];
    uint8_t frame_270[8];

    memset(frame_40, 0, 32);
    memset(frame_40, 0, 4);
    *(uint32_t *)frame_40 = 1;
    memset(frame_60, 0, 32);
    memset(frame_60, 0, 4);
    *(uint32_t *)frame_60 = 2;
    memset((void *)((uint64_t)frame_60 + 8), 0, 16);
    *(uint64_t *)((uint64_t)frame_60 + 8) = (uint64_t)frame_40;
    memset(frame_80, 0, 32);
    memset(frame_80, 0, 4);
    *(uint32_t *)frame_80 = 3;
    *(uint64_t *)((uint64_t)frame_80 + 8) = (uint64_t)frame_40;
    *(uint64_t *)((uint64_t)frame_80 + 16) = (uint64_t)frame_60;
    memset(frame_90, 0, 8);
    *(uint32_t *)frame_90 = (*(uint32_t *)frame_90 & 0xfffffff8) | 0x6;
    *(uint32_t *)frame_90 = (*(uint32_t *)frame_90 & 0xfffffe07) | 0x1f0;
    *(uint64_t *)frame_90 = (*(uint64_t *)frame_90 & 0xfffe0000000001ff) | 0x800000000000;
    filled((uint64_t)frame_150, argc);
    memcpy(frame_f0, frame_150, 92);
    for (int32_t local_1 = -1; local_1 < 4; local_1++) {
        *(uint32_t *)frame_180 = local_1;
        *(uint64_t *)((uint64_t)frame_180 + 8) = (uint64_t)1 << ((uint32_t)(local_1 + 33));
        *(uint32_t *)frame_190 = *(uint32_t *)frame_180;
        *(uint64_t *)((uint64_t)frame_190 + 8) = *(uint64_t *)((uint64_t)frame_180 + 8);
        swapped((struct s_82ad38 *)frame_1a0, (struct s_82ad38 *)frame_190);
        *(uint32_t *)frame_170 = *(uint32_t *)frame_1a0;
        *(uint64_t *)((uint64_t)frame_170 + 8) = *(uint64_t *)((uint64_t)frame_1a0 + 8);
        uint32_t local_2 = *(uint32_t *)frame_170;
        uint64_t local_3 = *(uint64_t *)((uint64_t)frame_170 + 8);
        filled((uint64_t)frame_200, local_1);
        memcpy(frame_260, frame_200, 92);
        uint32_t local_4 = total((uint64_t)frame_260, (uint32_t *)frame_f0);
        *(uint32_t *)frame_270 = *(uint32_t *)frame_90;
        *(uint64_t *)frame_270 = *(uint64_t *)frame_90;
        *(uint8_t *)((uint64_t)frame_270 + 6) = *(uint8_t *)((uint64_t)frame_90 + 6);
        printf("%d %ld %d %lu ", local_2, local_3, local_4, flagged((uint64_t)frame_270, local_1 * 9));
        uint32_t local_5 = punned((float)local_1 * 1.5f);
        printf("%d %ld\n", local_5, members(local_1 + 2));
    }
    uint32_t local_6 = deepest((struct s_e9f739 *)frame_80);
    printf("%d %d %d %s\n", local_6, *(uint32_t *)((uint64_t)frame_60 + 24), *(uint32_t *)*(uint64_t *)((uint64_t)frame_80 + 16), (uint64_t)frame_f0 + 80);
    return 132;
}
