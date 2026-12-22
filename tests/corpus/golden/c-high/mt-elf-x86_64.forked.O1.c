/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, FUN_00101070, FUN_00101080, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

int main(void)
{
    uint8_t frame_14[4];

    *(uint32_t *)frame_14 = 0;
    uint32_t local_1 = fork();
    uint64_t local_2;
    if (local_1 == 0) {
        /* in the child process */
        execl("/bin/true", "true", 0);
        _exit(127);
    } else {
        /* in the parent process */
        waitpid((uint64_t)local_1, frame_14, 0);
        printf("child %d\n", *(uint8_t *)(frame_14 + 1));
        local_2 = 0;
    }
    return local_2;
}
