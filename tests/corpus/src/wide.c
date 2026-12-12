/* Arithmetic wider than a register, floating point and bit manipulation. */
#include <stdint.h>
#include <stdio.h>

unsigned __int128 mul128(uint64_t a, uint64_t b) { return (unsigned __int128)a * b; }

uint64_t muldiv(uint64_t a, uint64_t b, uint64_t c) { return (unsigned __int128)a * b / c; }

__int128 add128(__int128 a, __int128 b) { return a + b; }

double average(const double *v, int n) {
    double total = 0.0;
    for (int i = 0; i < n; i++)
        total += v[i];
    return n ? total / n : 0.0;
}

float scale(float x, int k) { return x * (float)k + 0.5f; }

uint32_t rotl(uint32_t x, int r) { return (x << (r & 31)) | (x >> ((32 - r) & 31)); }

int popcount(uint64_t x) {
    int n = 0;
    while (x) {
        x &= x - 1;
        n++;
    }
    return n;
}

uint32_t hash(const char *s) {
    uint32_t h = 2166136261u;
    while (*s) {
        h ^= (uint8_t)*s++;
        h *= 16777619u;
    }
    return h;
}

int main(int argc, char **argv) {
    double values[4] = {1.5, 2.5, 3.5, 4.5};
    unsigned __int128 p = mul128(0x123456789abcdefULL, argc + 0xffffULL);
    printf("%llx %llu %f %f %x %d %x\n", (unsigned long long)(p >> 64),
           (unsigned long long)muldiv(1000000007ULL, argc, 3), average(values, 4),
           (double)scale(1.25f, argc), rotl(0xdeadbeef, argc), popcount((uint64_t)p),
           hash(argv[0]));
    return (int)add128(argc, -1);
}
