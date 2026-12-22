_Atomic uint64_t owner; /* shared by main, worker */
_Atomic uint64_t hits; /* shared by main, worker */

uint64_t _init(void)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = DAT_00103fe8;
    if (local_1 == 0) {
        local_2 = local_1;
    } else {
        local_3 = __gmon_start__();
        local_2 = local_3;
    }
    return local_2;
}

uint64_t FUN_00101020(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_00103fb0)();
    return local_1;
}

uint64_t FUN_00101030(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101040(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101050(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

uint64_t FUN_00101060(void)
{
    uint64_t local_1;

    local_1 = FUN_00101020();
    return local_1;
}

void entry(void)
{
    uint8_t stack_8[2147483640];
    uint64_t local_1;
    uint64_t local_2;
    uint64_t in_RAX;
    uint64_t stack_0;

    local_1 = (uint64_t)stack_8 & 0xfffffffffffffff0;
    local_2 = local_1 - 8;
    *(uint64_t *)local_2 = in_RAX;
    *(uint64_t *)(local_1 - 16) = local_2;
    __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, 0, 0);
}

uint64_t deregister_tm_clones(void)
{
    return (uint64_t)&completed_0;
}

uint64_t register_tm_clones(void)
{
    return 0;
}

uint64_t __do_global_dtors_aux(void)
{
    uint64_t local_1;
    uint64_t in_RAX;
    uint64_t local_2;

    if (completed_0 != 0) {
        local_1 = in_RAX;
    } else {
        if (DAT_00103ff8 != 0) {
            __cxa_finalize(__dso_handle);
        }
        local_2 = deregister_tm_clones();
        completed_0 = 1;
        local_1 = local_2;
    }
    return local_1;
}

uint64_t frame_dummy(void)
{
    uint64_t local_1;

    local_1 = register_tm_clones();
    return local_1;
}

/* Adds to the shared counter atomically and gives what it held before. */
uint64_t bump(uint64_t by)
{
    uint64_t before;

    before = atomic_fetch_add(&hits, by);
    return before;
}

/* Takes ownership if nobody has it yet. */
uint8_t claim(uint64_t me)
{
    uint8_t local_1;

    local_1 = atomic_compare_exchange_strong(&owner, &(uint64_t){0}, me);
    return local_1;
}

/* What each thread runs: one bump and one claim. */
uint64_t worker(uint64_t argument)
{
    bump(1);
    claim(argument);
    return 0;
}

/* Sets the owner and gives the previous one. */
uint64_t swap_owner(uint64_t me)
{
    uint64_t previous;

    previous = atomic_exchange(&owner, me);
    return previous;
}

int main(void)
{
    uint64_t frame_18;
    uint64_t local_1;

    pthread_create((pthread_t *)&frame_18, 0, (void *(*)(void *))worker, (void *)2);
    worker(1);
    pthread_join(frame_18, 0);
    local_1 = swap_owner(0);
    __printf_chk(2, "%ld %ld\n", hits, local_1);
    return 0;
}

void _fini(void)
{
    return;
}
