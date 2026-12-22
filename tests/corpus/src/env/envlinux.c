/* Asks Linux about its surroundings and prints the answers, as a diagnostic
   tool would. Harmless; it hides nothing and is never run by the tests. */
#include <stdio.h>
#include <string.h>
#include <sys/utsname.h>

__attribute__((noinline)) int tracer(void) {
    char line[128];
    int pid = 0;
    FILE *status = fopen("/proc/self/status", "r");
    if (!status)
        return -1;
    while (fgets(line, sizeof line, status))
        if (sscanf(line, "TracerPid: %d", &pid) == 1)
            break;
    fclose(status);
    return pid;
}

__attribute__((noinline)) int release(char *into, unsigned long size) {
    struct utsname name;
    if (uname(&name))
        return -1;
    strncpy(into, name.release, size - 1);
    into[size - 1] = 0;
    return 0;
}

__attribute__((noinline)) int maker(char *into, int size) {
    FILE *vendor = fopen("/sys/class/dmi/id/sys_vendor", "r");
    if (!vendor)
        return -1;
    char *got = fgets(into, size, vendor);
    fclose(vendor);
    return got ? 0 : -1;
}

int main(void) {
    char text[128] = "";
    printf("tracer %d\n", tracer());
    if (!release(text, sizeof text))
        printf("release %s\n", text);
    if (!maker(text, sizeof text))
        printf("maker %s", text);
    return 0;
}
