/* What the C of a decompiled program uses that C itself does not have.
   Compile with -fno-strict-overflow -fno-strict-aliasing: the program counts on both. */
#pragma once

/* The headers of the system show all they have only to who asks for it. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <stdbool.h>
#include <stdint.h>

/* Numbers that C has no name for. Those of a program need not be aligned. */
typedef unsigned __int128 uint128_t __attribute__((aligned(1)));
typedef __int128 int128_t __attribute__((aligned(1)));
#if defined(__clang__) || __GNUC__ >= 14
typedef unsigned _BitInt(256) uint256_t __attribute__((aligned(1)));
typedef unsigned _BitInt(512) uint512_t __attribute__((aligned(1)));
#else
/* An older gcc can keep numbers as wide as these, and not calculate with them. */
typedef struct { uint8_t bytes[32]; } uint256_t;
typedef struct { uint8_t bytes[64]; } uint512_t;
#endif

/* What a function takes of which nobody knows that. */
#if __STDC_VERSION__ >= 202311L
#define ANYTHING ...
#else
#define ANYTHING
#endif

/* Such a function. */
typedef uint64_t code(ANYTHING);

/* What stands between these two happens at once, as other threads see it. */
#define LOCK()
#define UNLOCK()

/* Where the function goes on that called this one. */
#define return_address() ((uintptr_t)__builtin_return_address(0))

/* What math.h has for operations of the processor. A program may well have functions of its
   own by the other names in there. */
int isnan(double);
float fabsf(float);
float sqrtf(float);
float ceilf(float);
float floorf(float);
float roundf(float);
double fabs(double);
double sqrt(double);
double ceil(double);
double floor(double);
double round(double);
long double fabsl(long double);
long double sqrtl(long double);
long double ceill(long double);
long double floorl(long double);
long double roundl(long double);

/* Whether a sum of numbers without a sign does not fit into its bits. */
static inline bool carry8(uint8_t a, uint8_t b)
{
    return (uint8_t)(a + b) < a;
}

static inline bool carry16(uint16_t a, uint16_t b)
{
    return (uint16_t)(a + b) < a;
}

static inline bool carry32(uint32_t a, uint32_t b)
{
    return (uint32_t)(a + b) < a;
}

static inline bool carry64(uint64_t a, uint64_t b)
{
    return (uint64_t)(a + b) < a;
}

static inline bool carry128(uint128_t a, uint128_t b)
{
    return (uint128_t)(a + b) < a;
}

/* Whether a sum of numbers with a sign does not. */
static inline bool scarry8(uint8_t a, uint8_t b)
{
    return (~(a ^ b) & (a ^ (a + b))) >> 7 & 1;
}

static inline bool scarry16(uint16_t a, uint16_t b)
{
    return (~(a ^ b) & (a ^ (a + b))) >> 15 & 1;
}

static inline bool scarry32(uint32_t a, uint32_t b)
{
    return (~(a ^ b) & (a ^ (a + b))) >> 31 & 1;
}

static inline bool scarry64(uint64_t a, uint64_t b)
{
    return (~(a ^ b) & (a ^ (a + b))) >> 63 & 1;
}

static inline bool scarry128(uint128_t a, uint128_t b)
{
    return (~(a ^ b) & (a ^ (a + b))) >> 127 & 1;
}

/* Whether a difference of numbers with a sign does not. */
static inline bool sborrow8(uint8_t a, uint8_t b)
{
    return ((a ^ b) & (a ^ (a - b))) >> 7 & 1;
}

static inline bool sborrow16(uint16_t a, uint16_t b)
{
    return ((a ^ b) & (a ^ (a - b))) >> 15 & 1;
}

static inline bool sborrow32(uint32_t a, uint32_t b)
{
    return ((a ^ b) & (a ^ (a - b))) >> 31 & 1;
}

static inline bool sborrow64(uint64_t a, uint64_t b)
{
    return ((a ^ b) & (a ^ (a - b))) >> 63 & 1;
}

static inline bool sborrow128(uint128_t a, uint128_t b)
{
    return ((a ^ b) & (a ^ (a - b))) >> 127 & 1;
}

/* How many bits are set. */
static inline int popcount8(uint8_t a)
{
    return __builtin_popcountll(a);
}

static inline int popcount16(uint16_t a)
{
    return __builtin_popcountll(a);
}

static inline int popcount32(uint32_t a)
{
    return __builtin_popcountll(a);
}

static inline int popcount64(uint64_t a)
{
    return __builtin_popcountll(a);
}

static inline int popcount128(uint128_t a)
{
    return popcount64(a) + popcount64(a >> 64);
}

/* How many bits before the first that is set are not. */
static inline int lzcount8(uint8_t a)
{
    return a ? __builtin_clzll(a) - 56 : 8;
}

static inline int lzcount16(uint16_t a)
{
    return a ? __builtin_clzll(a) - 48 : 16;
}

static inline int lzcount32(uint32_t a)
{
    return a ? __builtin_clzll(a) - 32 : 32;
}

static inline int lzcount64(uint64_t a)
{
    return a ? __builtin_clzll(a) : 64;
}

static inline int lzcount128(uint128_t a)
{
    return a >> 64 ? lzcount64(a >> 64) : 64 + lzcount64(a);
}

/* A floating-point number and a whole one that have the same bits. */
static inline float as_float(uint32_t from)
{
    union { uint32_t from; float to; } both = { from };
    return both.to;
}

static inline uint32_t as_uint32(float from)
{
    union { float from; uint32_t to; } both = { from };
    return both.to;
}

static inline double as_double(uint64_t from)
{
    union { uint64_t from; double to; } both = { from };
    return both.to;
}

static inline uint64_t as_uint64(double from)
{
    union { double from; uint64_t to; } both = { from };
    return both.to;
}

static inline long double as_long_double(uint128_t from)
{
    union { uint128_t from; long double to; } both = { from };
    return both.to;
}

static inline uint128_t as_uint80(long double from)
{
    union { long double from; uint128_t to; } both = { from };
    return both.to;
}

/* What instructions on vectors do, by the names of those. Most make a number of each two that
   are at the same place in `a` and `b`. What is true there has all its bits set. */
#define ON_EACH(number, made) \
    typedef number numbers __attribute__((vector_size(sizeof a))); \
    union { __typeof__(a) all; numbers each; } x = { a }, y = { b }; \
    x.each = (numbers)(made); \
    return x.all

static inline uint128_t vpandn_avx(uint128_t a, uint128_t b)
{
    ON_EACH(uint64_t, ~x.each & y.each);
}

static inline uint128_t vpcmpeqb_avx(uint128_t a, uint128_t b)
{
    ON_EACH(uint8_t, x.each == y.each);
}

static inline uint128_t vpcmpgtb_avx(uint128_t a, uint128_t b)
{
    ON_EACH(int8_t, x.each > y.each);
}

static inline uint256_t vpand_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint64_t, x.each & y.each);
}

static inline uint256_t vpandn_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint64_t, ~x.each & y.each);
}

static inline uint256_t vpor_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint64_t, x.each | y.each);
}

static inline uint256_t vpcmpeqb_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint8_t, x.each == y.each);
}

static inline uint256_t vpcmpeqd_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint32_t, x.each == y.each);
}

static inline uint256_t vpcmpgtb_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(int8_t, x.each > y.each);
}

static inline uint256_t vpminub_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint8_t, (x.each & (numbers)(x.each < y.each)) | (y.each & (numbers)(x.each >= y.each)));
}

static inline uint256_t vpminud_avx2(uint256_t a, uint256_t b)
{
    ON_EACH(uint32_t, (x.each & (numbers)(x.each < y.each)) | (y.each & (numbers)(x.each >= y.each)));
}

/* Each byte is the one of `a` that `b` has the number of there, or 0 if that has its highest bit
   set. */
static inline uint128_t vpshufb_avx(uint128_t a, uint128_t b)
{
    union { uint128_t all; uint8_t each[16]; } x = { a }, y = { b };
    for (int at = 0; at < 16; at++)
        y.each[at] = y.each[at] & 0x80 ? 0 : x.each[y.each[at] & 15];
    return y.all;
}

/* The highest bits of the four numbers in a vector, or of two, next to each other. What the
   register held that they go to (`old`) says nothing. */
static inline uint32_t movmskps(uint32_t old, uint128_t a)
{
    (void)old;
    return (a >> 31 & 1) | (a >> 62 & 2) | (a >> 93 & 4) | (a >> 124 & 8);
}

static inline uint32_t movmskpd(uint32_t old, uint128_t a)
{
    (void)old;
    return (a >> 63 & 1) | (a >> 126 & 2);
}

/* These move a vector, and differ in how wide it is and in whether the place has to be aligned.
   The first three are for a store that does not go through the cache. */
#define vmovntdq_avx(a) (a)
#define vmovntdq_avx512vl(a) (a)
#define vmovntdq_avx512f(a) (a)
#define vmovdqa64_avx512vl(a) (a)
#define vmovdqa64_avx512f(a) (a)
#define vmovdqu64_avx512vl(a) (a)
#define vmovdqu64_avx512f(a) (a)
#define vmovdqu8_avx512vl(a) (a)

/* The newer instructions, of AVX-512, are for vectors of 128 bits as well as of 256 if their name
   ends so. A vector of 128 bits has zeros above it here. */
#define vpminub_avx512vl vpminub_avx2
#define vpminud_avx512vl vpminud_avx2

static inline uint256_t vpaddb_avx512vl(uint256_t a, uint256_t b)
{
    ON_EACH(uint8_t, x.each + y.each);
}

static inline uint256_t vpsubb_avx512vl(uint256_t a, uint256_t b)
{
    ON_EACH(uint8_t, x.each - y.each);
}

static inline uint512_t vbroadcastss_avx512f(uint32_t a)
{
    union { uint32_t each[16]; uint512_t all; } made;
    for (int at = 0; at < 16; at++)
        made.each[at] = a;
    return made.all;
}

/* Each bit is the one of `table` that the bits of `a`, `b` and `c` at its place count up to. */
static inline uint256_t vpternlogd_avx512vl(uint256_t a, uint256_t b, uint256_t c, uint8_t table)
{
    typedef uint64_t numbers __attribute__((vector_size(sizeof a)));
    union { uint256_t all; numbers each; } x = { a }, y = { b }, z = { c };
    numbers made = { 0 };
    for (int at = 0; at < 8; at++) {
        numbers here = (at & 4 ? x.each : ~x.each) & (at & 2 ? y.each : ~y.each);
        if (table >> at & 1)
            made |= here & (at & 1 ? z.each : ~z.each);
    }
    x.each = made;
    return x.all;
}

/* These make a mask, which has a bit for each number. It is set where something is true. */
#define FOR_EACH(number, true_at) \
    typedef number numbers __attribute__((vector_size(sizeof a))); \
    union { __typeof__(a) all; numbers each; } x = { a }, y = { b }; \
    uint64_t mask = 0; \
    for (unsigned at = 0; at < sizeof a / sizeof(number); at++) \
        mask |= (uint64_t)(true_at) << at; \
    return mask

static inline uint64_t vpcmpeqb_avx512vl(uint256_t a, uint256_t b)
{
    FOR_EACH(uint8_t, x.each[at] == y.each[at]);
}

static inline uint64_t vpcmpeqd_avx512vl(uint256_t a, uint256_t b)
{
    FOR_EACH(uint32_t, x.each[at] == y.each[at]);
}

static inline uint64_t vptestmb_avx512vl(uint256_t a, uint256_t b)
{
    FOR_EACH(uint8_t, (x.each[at] & y.each[at]) != 0);
}

static inline uint64_t vptestnmb_avx512vl(uint256_t a, uint256_t b)
{
    FOR_EACH(uint8_t, (x.each[at] & y.each[at]) == 0);
}

static inline uint64_t vptestnmd_avx512vl(uint256_t a, uint256_t b)
{
    FOR_EACH(uint32_t, (x.each[at] & y.each[at]) == 0);
}

/* What is asked is in `how`: 0 for `a == b`, 1 for `a < b`, 2 for `a <= b`, 3 for nothing, and 4
   more for the opposite. */
static inline uint64_t vpcmpub_avx512vl(uint256_t a, uint256_t b, uint8_t how)
{
    bool opposite = how & 4;
    how &= 3;
    FOR_EACH(uint8_t, opposite != ((how == 0 && x.each[at] == y.each[at]) ||
                                   (how == 1 && x.each[at] < y.each[at]) ||
                                   (how == 2 && x.each[at] <= y.each[at])));
}

/* Whether the processor runs this outside of a transaction. One without any does not know the
   instruction. */
static inline bool xtest(void)
{
    bool none = true;
#if defined(__x86_64__) || defined(__i386__)
    __asm__ volatile("xtest" : "=@ccz"(none));
#endif
    return none;
}
