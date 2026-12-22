/* Asks Windows about its surroundings and prints the answers, as a
   diagnostic tool would. Harmless; it hides nothing and is never run by
   the tests. */
#include <intrin.h>
#include <stdio.h>
#include <windows.h>

__attribute__((noinline)) int debugger_attached(void) { return IsDebuggerPresent() != 0; }

__attribute__((noinline)) int debug_flag(void) {
    return *((unsigned char *)__readgsqword(0x60) + 2);
}

__attribute__((noinline)) int under_hypervisor(void) {
    int regs[4];
    __cpuid(regs, 1);
    return (regs[2] >> 31) & 1;
}

__attribute__((noinline)) unsigned long build_number(void) {
    return *(volatile unsigned long *)0x7ffe0260ULL;
}

__attribute__((noinline)) unsigned long uptime(void) { return GetTickCount(); }

__attribute__((noinline)) const char *greeting(void) {
    /* One plain branch on an answer, to show what depends on it. */
    if (IsDebuggerPresent())
        return "a debugger is attached";
    return "no debugger";
}

int main(void) {
    printf("debugger %d %d\n", debugger_attached(), debug_flag());
    printf("hypervisor %d, looking for %s\n", under_hypervisor(), "VBoxGuest");
    printf("build %lu, up %lu ms\n", build_number(), uptime());
    puts(greeting());
    return 0;
}
