uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

/* Greatest common divisor, by Euclid's remainders. */
uint64_t gcd(uint64_t a, uint32_t b)
{
    uint64_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint32_t local_7;

    if (b == 0) {
        local_1 = a;
    } else {
        local_2 = (uint32_t)a;
        local_3 = b;
        while (1) {
            if (local_3 == 0) {
                local_4 = 0;
            } else {
                local_4 = local_2 / local_3;
            }
            local_5 = (uint64_t)local_3;
            local_6 = local_4 * local_3;
            local_7 = local_2 - local_6;
            if (local_2 == local_6) break;
            local_2 = local_3;
            local_3 = local_7;
        }
        local_1 = local_5;
    }
    return local_1;
}

/* The n-th Fibonacci number, by plain recursion. */
uint64_t fib(int32_t n)
{
    uint32_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    bool local_4;
    int32_t local_5;
    uint64_t local_6;

    if (2 <= n) {
        local_1 = n;
        local_2 = 0;
        do {
            local_3 = fib(local_1 - 1);
            local_4 = 4 <= local_1;
            local_1 -= 2;
            local_2 = local_3 + local_2;
        } while (local_4);
        local_5 = local_1;
        local_6 = local_2;
    } else {
        local_5 = n;
        local_6 = 0;
    }
    return local_6 + (uint64_t)local_5;
}

/* Sorts a small code into one of a few classes through a switch. */
uint32_t classify(uint32_t c)
{
    uint32_t local_1;

    if (7 < c) {
        local_1 = 0xffffffff;
    } else {
        local_1 = ((uint32_t *)DAT_0100046c)[c];
    }
    return local_1;
}

/* The sum of 1 to n. */
uint32_t sum_to(int32_t n)
{
    uint32_t local_1;

    if (n < 1) {
        local_1 = 0;
    } else {
        local_1 = (n << 1) + (uint32_t)(((uint64_t)(n - 1) * (uint64_t)(n - 2)) >> 1) - 1;
    }
    return local_1;
}

/* Counts the Collatz steps from n down to 1. */
uint32_t collatz(uint64_t n)
{
    uint64_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint64_t local_4;
    uint32_t local_5;

    if (n != 1) {
        local_1 = n;
        local_2 = 0;
        while (1) {
            local_3 = local_2 + 1;
            if ((local_1 & 0x1) == 0) {
                local_4 = local_1 >> 1;
            } else {
                local_4 = local_1 * 3 + 1;
            }
            if (local_4 == 1) break;
            local_1 = local_4;
            local_2 = local_3;
        }
        local_5 = local_3;
    } else {
        local_5 = 0;
    }
    return local_5;
}

int main(int argc, char **argv)
{
    int32_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint64_t local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint32_t local_8;
    uint64_t local_9;
    int32_t local_10;
    uint32_t local_11;
    uint32_t local_12;
    uint64_t local_13;
    uint32_t local_14;
    uint64_t local_15;
    uint32_t local_16;
    uint64_t local_17;
    uint64_t local_18;
    uint32_t local_19;
    uint64_t local_20;
    uint64_t local_21;
    uint64_t local_22;
    uint64_t local_23;
    uint64_t local_24;
    uint32_t local_25;
    uint64_t local_26;
    uint32_t local_27;
    uint64_t local_28;
    uint64_t local_29;

    if (argc < 2) {
        local_1 = 10;
    } else {
        local_2 = strtol((char *)*(uint64_t *)((uint64_t)argv + 8), 0, 10);
        local_1 = (uint32_t)local_2;
    }
    local_3 = local_1 * 12;
    local_4 = 18;
    while (1) {
        local_5 = (uint64_t)local_4;
        if (local_4 == 0) {
            local_6 = 0;
        } else {
            local_6 = local_3 / local_4;
        }
        local_7 = local_6 * local_4;
        local_8 = local_3 - local_7;
        if (local_3 == local_7) break;
        local_3 = local_4;
        local_4 = local_8;
    }
    local_9 = fib(local_1);
    local_10 = 0 - local_1;
    if (local_10 < 0) {
        local_11 = local_1 & 0x7;
    } else {
        local_11 = -(local_10 & 0x7);
    }
    if (local_11 >> 31 != 0) {
        if (1 <= local_1) {
            local_12 = 0;
        } else {
            local_12 = 1;
        }
        local_13 = 0xffffffff;
        local_14 = local_1 - 1;
        local_15 = 0xffffffff;
    } else {
        local_16 = ((uint32_t *)DAT_0100046c)[local_11];
        if (local_1 < 1) {
            local_12 = 1;
        } else {
            local_12 = 0;
        }
        local_13 = (uint64_t)local_16;
        local_14 = local_1 - 1;
        local_15 = (uint64_t)local_16;
    }
    switch (local_12) {
    case 0:
        local_17 = local_13;
        local_18 = (local_1 << 1) + (uint32_t)(((uint64_t)local_14 * (uint64_t)(local_1 - 2)) >> 1) - 1;
        local_19 = 1;
        break;
    default:
        if (local_1 == 0) {
            local_19 = 0;
        } else {
            local_19 = 1;
        }
        local_20 = 0;
        local_21 = 0;
        local_17 = local_15;
        local_18 = 0;
    }
    switch (local_19) {
    case 0:
        local_22 = local_15;
        local_23 = local_20;
        local_24 = local_21;
        break;
    default:
        local_25 = 0;
        local_26 = (uint64_t)(int32_t)(local_1 + 1);
        while (1) {
            local_27 = local_25 + 1;
            local_28 = (uint64_t)local_27;
            if ((local_26 & 0x1) == 0) {
                local_29 = local_26 >> 1;
            } else {
                local_29 = local_26 * 3 + 1;
            }
            if (local_29 == 1) break;
            local_25 = local_27;
            local_26 = local_29;
        }
        local_22 = local_17;
        local_23 = local_18;
        local_24 = local_28;
    }
    printf("gcd=%u fib=%ld class=%d sum=%d collatz=%d\n", local_5, local_9, local_22, local_23, local_24);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010894(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_01020a28)[2])();
    return local_1;
}
