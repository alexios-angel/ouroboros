/* Writes fields of the Windows process block, and reaches the block through
   the system library as well as through the thread register. Harmless, and
   never run by the tests. */
#include <intrin.h>

void *__stdcall RtlGetCurrentPeb(void);

__attribute__((noinline)) void set_session(unsigned long id) {
    *(unsigned long *)((char *)__readgsqword(0x60) + 0x2c0) = id;
}

__attribute__((noinline)) void *base_by_call(void) {
    return *(void **)((char *)RtlGetCurrentPeb() + 0x10);
}

__attribute__((noinline)) void set_heap_by_call(void *heap) {
    *(void **)((char *)RtlGetCurrentPeb() + 0x30) = heap;
}

int main(int argc, char **argv) {
    set_session((unsigned long)argc);
    set_heap_by_call(argv);
    return base_by_call() != 0;
}
