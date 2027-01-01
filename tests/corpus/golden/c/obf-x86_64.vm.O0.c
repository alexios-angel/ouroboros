/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint8_t code_gcd[19] = {6, 1, 14, 1, 2, 0, 5, 2, 1, 1, 0, 1, 1, 1, 2, 7, 239, 8};
uint8_t code_steps[20] = {0, 1, 1, 2, 0, 1, 0, 1, 3, 4, 0, 1, 0, 1, 7, 3, 0, 1, 8};
uint8_t code_triple[22] = {0, 1, 0, 0, 2, 3, 0, 3, 1, 6, 2, 8, 2, 1, 0, 3, 2, 3, 7, 245, 8, 1};

uint64_t vm_run(uint64_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint32_t frame_28[6];
    uint64_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    int8_t local_6;
    uint64_t local_7;
    uint32_t local_8;
    uint32_t local_9;
    uint64_t local_10;

    frame_28[0] = param_2;
    frame_28[1] = param_3;
    frame_28[2] = 0;
    frame_28[3] = 0;
    local_1 = param_1;
    do {
        switch (*(uint8_t *)local_1) {
        case 0:
            frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = (uint32_t)*(uint8_t *)(local_1 + 2);
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 1:
            frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 2:
            frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)] + frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 3:
            frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] - frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 4:
            frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] * frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 5:
            frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] = frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] % frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 2) & 0x3)];
            local_4 = local_1 + 3;
            local_5 = 1;
            break;
        case 6:
            local_6 = *(uint8_t *)(local_1 + 2);
            local_7 = local_1 + 3;
            if (frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_1 + 1) & 0x3)] != 0) {
                local_4 = local_7;
            } else {
                local_4 = local_7 + (uint64_t)local_6;
            }
            local_5 = 1;
            break;
        case 7:
            local_4 = local_1 + 1 + (uint64_t)(int32_t)((uint32_t)(int8_t)*(uint8_t *)(local_1 + 1) + 1);
            local_5 = 1;
            break;
        case 8:
            local_8 = 2;
            local_5 = 0;
            break;
        default:
            local_8 = 1;
            local_5 = 0;
        }
        switch (local_5) {
        case 0:
            local_3 = local_8;
            local_9 = 0;
            break;
        default:
            local_3 = 0;
            local_9 = 1;
        }
        local_2 = local_1;
        local_1 = local_4;
    } while (local_9);
    switch (local_3) {
    case 1:
        local_10 = 0;
        break;
    default:
        local_10 = (uint64_t)frame_28[(uint64_t)(int32_t)((uint32_t)*(uint8_t *)(local_2 + 1) & 0x3)];
    }
    return local_10;
}

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;

    local_1 = param_2;
    local_2 = param_1;
    while (local_1 != 0) {
        local_3 = local_2 % local_1;
        local_2 = local_1;
        local_1 = local_3;
    }
    return local_2;
}

uint64_t virt_gcd(uint32_t param_1, uint32_t param_2)
{
    uint64_t local_1;

    local_1 = vm_run((uint64_t)code_gcd, param_1, param_2);
    return local_1;
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint64_t virt_steps(uint32_t param_1)
{
    uint64_t local_1;

    local_1 = vm_run((uint64_t)code_steps, param_1, 0);
    return local_1;
}

uint32_t plain_triple(uint32_t param_1)
{
    uint32_t local_1;
    uint32_t local_2;

    local_1 = 0;
    for (local_2 = 3; local_2 != 0; local_2--) {
        local_1 += param_1;
    }
    return local_1;
}

uint64_t virt_triple(uint32_t param_1)
{
    uint64_t local_1;

    local_1 = vm_run((uint64_t)code_triple, param_1, 0);
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;
    uint64_t local_6;
    uint32_t local_7;
    uint64_t local_8;
    uint32_t local_9;

    if (param_1 <= 1) {
        local_1 = 48;
    } else {
        local_2 = atoi((char *)*(uint64_t *)((uint64_t)param_2 + 8));
        local_1 = local_2;
    }
    local_3 = param_1 * 36;
    local_4 = virt_triple(local_1);
    local_5 = plain_triple(local_1);
    local_6 = virt_steps(local_1);
    local_7 = plain_steps(local_1);
    local_8 = virt_gcd(local_1, local_3);
    local_9 = plain_gcd(local_1, local_3);
    printf("%u %u %u %u %u %u\n", (uint64_t)local_9, (uint64_t)(uint32_t)local_8, (uint64_t)local_7, (uint64_t)(uint32_t)local_6, (uint64_t)local_5, (uint32_t)local_4);
    return 0;
}
