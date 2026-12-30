"""Tell whether the C that `ouro` writes for a function does what its machine code does.

    uv run --with unicorn -m tools.behave tests/corpus/elf-x86_64/basic.O2

For each function of the C it says one of three things:

- `same`: the two did the same in every try.
- `different`: in one try they did not. The simplest start found that shows it is given.
- `not told`: nothing can be said, and why.

The C of one function is compiled by itself, and what comes of it is put into an emulator
beside the memory of the program. Both codes are then run from the same start. No program is
started: one function runs at a time, and what it calls never runs.

- A start is made up from a number, the seed: what the function is given, and all memory it
  may come to. Every address leads to memory, but for the lowest ones, so that what is read
  can be followed. What a function finds at an address depends on the seed alone.
- A call is only noted. It gives back a number made from the seed, from who is called and
  from what is passed, and changes nothing else.
- The two are the same if they make the same calls in the same order, if memory holds the
  same at each call and at the end, but for the stack, and if they give back the same, as
  wide as the C says it is. Calls that change nothing may come in any order among themselves:
  C leaves open which argument is worked out first.
- Copying memory and dividing numbers of 128 bits is done here and is not taken for a call: a
  compiler writes it out or calls for it, as it likes.
- Where the C calls a function of the program and the original does not, that function's own
  code runs in place: a compiler may have written it out there.
- A start at which the original touches the lowest addresses, divides by zero, or runs for
  more than 100,000 steps says nothing, and the next one is taken. So it is where the two
  differ but the original read something on its stack that nobody had written, or where the C
  stepped out of an array of its own: no caller of the real program gives such a start.
"""
