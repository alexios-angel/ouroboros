/* What the C of a decompiled program uses that C itself does not have. */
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

/* This is for a store that does not go through the cache, of 128 bits or of 256. */
#define vmovntdq_avx(a) (a)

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
