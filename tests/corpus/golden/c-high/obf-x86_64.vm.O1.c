/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

uint8_t code_triple[22] = {0, 1, 0, 0, 2, 3, 0, 3, 1, 6, 2, 8, 2, 1, 0, 3, 2, 3, 7, 245, 8, 1};
uint8_t code_steps[20] = {0, 1, 1, 2, 0, 1, 0, 1, 3, 4, 0, 1, 0, 1, 7, 3, 0, 1, 8};
uint8_t code_gcd[19] = {6, 1, 14, 1, 2, 0, 5, 2, 1, 1, 0, 1, 1, 1, 2, 7, 239, 8};

uint64_t vm_run(uint64_t param_1, uint32_t param_2, uint32_t param_3)
{
    uint32_t frame_28[6];

    frame_28[0] = param_2;
    frame_28[1] = param_3;
    frame_28[2] = 0;
    frame_28[3] = 0;
    uint32_t local_1;
    bool local_2;
    uint64_t local_3;
    uint64_t local_9;
    do {
        switch (*(uint8_t *)param_1) {
        case 0:
            frame_28[(uint32_t)*(uint8_t *)(param_1 + 1) & 0x3] = *(uint8_t *)(param_1 + 2);
            local_3 = param_1 + 3;
            local_1 = 0;
            local_2 = true;
            break;
        case 1:
            frame_28[(uint32_t)*(uint8_t *)(param_1 + 1) & 0x3] = frame_28[(uint32_t)*(uint8_t *)(param_1 + 2) & 0x3];
            local_3 = param_1 + 3;
            local_1 = 0;
            local_2 = true;
            break;
        case 2:
            {
                uint8_t local_4 = *(uint8_t *)(param_1 + 1);
                frame_28[(uint32_t)local_4 & 0x3] += frame_28[(uint32_t)*(uint8_t *)(param_1 + 2) & 0x3];
                local_3 = param_1 + 3;
                local_1 = 0;
                local_2 = true;
                break;
            }
        case 3:
            {
                uint8_t local_5 = *(uint8_t *)(param_1 + 1);
                frame_28[(uint32_t)local_5 & 0x3] -= frame_28[(uint32_t)*(uint8_t *)(param_1 + 2) & 0x3];
                local_3 = param_1 + 3;
                local_1 = 0;
                local_2 = true;
                break;
            }
        case 4:
            {
                uint8_t local_6 = *(uint8_t *)(param_1 + 1);
                frame_28[(uint32_t)local_6 & 0x3] *= frame_28[(uint32_t)*(uint8_t *)(param_1 + 2) & 0x3];
                local_3 = param_1 + 3;
                local_1 = 0;
                local_2 = true;
                break;
            }
        case 5:
            {
                uint8_t local_7 = *(uint8_t *)(param_1 + 1);
                frame_28[(uint32_t)local_7 & 0x3] %= frame_28[(uint32_t)*(uint8_t *)(param_1 + 2) & 0x3];
                local_3 = param_1 + 3;
                local_1 = 0;
                local_2 = true;
                break;
            }
        case 6:
            {
                uint64_t local_8 = param_1 + 3;
                local_3 = frame_28[(uint32_t)*(uint8_t *)(param_1 + 1) & 0x3] != 0 ? local_8 : (int64_t)(int8_t)*(uint8_t *)(param_1 + 2) + local_8;
                local_1 = 0;
                local_2 = true;
                break;
            }
        case 7:
            local_3 = param_1 + 2 + (int64_t)(int8_t)*(uint8_t *)(param_1 + 1);
            local_1 = 0;
            local_2 = true;
            break;
        case 8:
            local_1 = 2;
            local_2 = false;
            break;
        default:
            local_1 = 1;
            local_2 = false;
        }
        local_9 = param_1;
        param_1 = local_3;
    } while (local_2);
    switch (local_1) {
    case 1:
        return 0;
    default:
        return frame_28[(uint32_t)*(uint8_t *)(local_9 + 1) & 0x3];
    }
}

uint32_t plain_gcd(uint32_t param_1, uint32_t param_2)
{
    while (param_2 != 0) {
        uint32_t local_1 = param_2;
        param_2 = param_1 % param_2;
        param_1 = local_1;
    }
    return param_1;
}

uint64_t virt_gcd(uint32_t param_1, uint32_t param_2)
{
    return vm_run((uint64_t)code_gcd, param_1, param_2);
}

uint32_t plain_steps(uint32_t param_1)
{
    return param_1 * 3 - 4;
}

uint64_t virt_steps(uint32_t param_1)
{
    return vm_run((uint64_t)code_steps, param_1, 0);
}

uint32_t plain_triple(uint32_t param_1)
{
    return param_1 * 3;
}

uint64_t virt_triple(uint32_t param_1)
{
    return vm_run((uint64_t)code_triple, param_1, 0);
}

int main(int argc, char **argv)
{
    uint32_t local_1;

    if (argc > 1) {
        local_1 = atoi(argv[1]);
    } else {
        local_1 = 48;
    }
    uint32_t local_2 = argc * 36;
    uint32_t local_3 = virt_triple(local_1);
    uint32_t local_4 = plain_triple(local_1);
    uint32_t local_5 = virt_steps(local_1);
    uint32_t local_6 = plain_steps(local_1);
    uint32_t local_7 = virt_gcd(local_1, local_2);
    printf("%u %u %u %u %u %u\n", plain_gcd(local_1, local_2), local_7, local_6, local_5, local_4, local_3);
    return 0;
}
