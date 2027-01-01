"""Tell whether the C that `ouro` writes for a function does what its machine code does.

    uv run --with unicorn --with capstone -m tools.behave tests/corpus/elf-x86_64/basic.O2

C that is there already, from `ouro` or from another program, is given with `--c`: a file, or a
folder of them. It may say nothing but the functions, with what they call by the names that the
program has for it, or as `FUN_` with its address. Source files with their headers, as `ouro`
writes them for a whole program, are read as a compiler reads them: each function knows what its
own file includes, and no more.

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
- A compiler splits pieces off from functions, such as what cleans up after an exception, and
  gives them an entry of their own. Such a piece works in the frame of its function. Where the
  original looks there for the guard of the stack, or for where to go back to, and has put
  nothing in that place itself, both are started once more with it there, as in the program.
- A call is only noted. It gives back a number made from the seed, from who is called and
  from what is passed, and changes nothing else. Where that is an address, it is none at
  times, as from `malloc`.
- The two are the same if they make the same calls in the same order, if memory holds the
  same at each call and at the end, but for the stack, and if they give back the same, as
  wide as the C says it is. Calls that change nothing may come in any order among themselves:
  C leaves open which argument is worked out first.
- Copying memory and dividing numbers of 128 bits is done here and is not taken for a call: a
  compiler writes it out or calls for it, as it likes.
- Where the C calls a function of the program and the original does not, that function's own
  code runs in place: a compiler may have written it out there.
- C that says nothing but the functions may pass what was only left in a register. So where it
  passes something else than the original, the own code of who is called is run with both, and
  what that calls as well. If nobody can tell the difference, there is none. If that cannot be
  known, because there is no such code, the start says nothing.
- A function of the program that never touches the place of a result gives nothing back. The
  original may still have its own result there, so the two are also compared that way.
- What the C leaves out of a call, or says it does not know, is not passed. So who is called
  is run once more with something else there, and if it makes something of that, the two are
  different.
- A program without libraries chooses some functions when it starts, such as the best `strlen`
  for the processor. That choice is made here too, for one that can do nothing special.
- Asking the system for a service is a call too: of `sys_` with its name, or of `syscall` with
  its number. The name alone is the library's function, which gives back something else.
- The emulator does not know the instructions of AVX and AVX-512. What those do is worked out
  here (`vectors.py`), and each was held against a real processor (`ask_processor.py`).
- What an instruction asks the processor, such as whether a transaction is running (`xtest`) or
  what time it is (`rdtsc`), is a call too. So the code is run for one answer and for the other.
  One that is there to stop the program (`ud2`) is a call that nobody comes back from.
- A start at which the original touches the lowest addresses, divides by zero, runs for more
  than 100,000 steps, comes to an instruction that nobody here knows, or needs more than 2 MiB
  says nothing, and the next one is taken. So it is where the two differ but the original read
  something on its stack that nobody had written, or where the C stepped out of an array of its
  own: no caller of the real program gives such a start.

A variable that the C never set would let the compiler leave out all that comes to where it is
read. Here it begins with something that no code can count on: what the stack holds, if others
are told where it is. One named `in_RAX` begins with what that register held. The C that may read
a variable nobody has set is told of beside the verdict, and counted: it is no C one can rely on.

What is on the stack is not held against each other, as each code puts its variables where it
likes. But behind an address there that both pass, the C may have left something else for who is
called. If that one's own code makes something of it, this is told of beside the verdict too, and
counted. No difference is what the original has not written there itself, and where an object of
the stack lies. Nothing is said of who has no code here.
"""
