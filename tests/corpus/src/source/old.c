/* C as it was before 1989, and macros that hide what they are, as in programs written to
   be hard to read. */
#define each(i, n) for (i = 0; i < (n); i++)
#define when(x) break; case x:
#define o(a, b) a##b
#define say(x) printf("%s %d\n", #x, x)
#define I ++n,
#define V n *= 5,
#define begin {
#define end }
/* Parameters declared after the name, one narrower than what is passed and one not at all. */
joined(a, b, n) char a; float b; begin
    return a * b + n;
end

/* A number written in signs, each of which is a step towards it. */
counted(n) { return I I V I V I I n; }
/* The name of a pointer to a function, called with and without a star. */
twice(f, x) int (*f)(); { return f(f(x)) + (*f)(x); }

next(x) { return x + 1; }

/* An index may stand before its array. */
mixed(p) char *p; begin
    int i, sum = 0;
    each(i, 4) switch (i[p]) begin
        default: sum += 100;
        when('a') sum++;
        when('b') sum += 10; o(got, o) out;
    end
out:
    return sum;
end

main(c, v) char **v; begin
    int i = c, total = 0;
    char *s = "abab" + 1;
    if (c < 0) return c + 5;
    say(joined(300, 2.5, c));
    say(twice(next, 5));
    say(mixed("aaca")), say(mixed(s));
    say(counted(c));
    total += main(-3, v);
    return i = total, 3[s] ? i : -1;
end
