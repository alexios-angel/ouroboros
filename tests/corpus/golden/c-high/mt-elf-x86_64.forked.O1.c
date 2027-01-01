/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, FUN_00101070, FUN_00101080, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void)
{
    uint8_t frame_14[4];

    *(uint32_t *)frame_14 = 0;
    uint32_t local_1 = fork();
    if (local_1 == 0) {
        /* in the child process */
        execl("/bin/true", "true", (uint64_t)0);
        _exit(127);
    }
    /* in the parent process */
    waitpid(local_1, (int *)frame_14, 0);
    printf("child %d\n", *(uint8_t *)((uint64_t)frame_14 + 1));
    return 0;
}
