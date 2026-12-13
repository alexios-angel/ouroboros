"""A small program that exercises branches, a loop, a class, a nested
function, calls, a string constant, and Python's own ways of running things
side by side: a thread, a generator and a coroutine."""

import threading


def gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def classify(n):
    if n == 0:
        return "zero"
    if n == 1:
        return "one"
    return "many"


class Square:
    def __init__(self, side):
        self.side = side

    def area(self):
        return self.side * self.side


def total(values):
    def double(value):
        return value * 2

    return sum(double(value) for value in values)


def evens(limit):
    yield from range(0, limit, 2)


async def later(value):
    return value


if __name__ == "__main__":
    worker = threading.Thread(target=print, args=(list(evens(6)),))
    worker.start()
    worker.join()
    square = Square(gcd(12, 18))
    print(classify(square.area() % 5), total([1, 2, 3]))
