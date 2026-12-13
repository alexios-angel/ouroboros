# the module's own code
block = 0  # not structured yet: the blocks run by number
while True:
    if block == 0:
        __doc__ = "A small program that exercises branches, a loop, a class, a nested\nfunction, calls, a string constant, and Python's own ways of running things\nside by side: a thread, a generator and a coroutine."
        import threading

        # gcd is defined here; it is printed on its own
        # classify is defined here; it is printed on its own
        Square = __build_class__(Square, "Square")
        # total is defined here; it is printed on its own
        # evens is defined here; it is printed on its own
        # later is defined here; it is printed on its own
        if not (__name__ == "__main__"):
            block = 2
            continue
        block = 1
        continue
    elif block == 1:
        worker = threading.Thread(target=print, args=(list(evens(6)),))
        worker.start()
        worker.join()
        square = Square(gcd(12, 18))
        print(classify(square.area() % 5), total([1, 2, 3]))
        break
    elif block == 2:
        break


def gcd(a, b):  # gcd
    block = 0  # not structured yet: the blocks run by number
    while True:
        if block == 0:
            block = 1
            continue
        elif block == 1:
            if not b:
                block = 3
                continue
            block = 2
            continue
        elif block == 2:
            b, a = a % b, b
            block = 1
            continue
        elif block == 3:
            return a


def classify(n):  # classify
    block = 0  # not structured yet: the blocks run by number
    while True:
        if block == 0:
            if not (n == 0):
                block = 2
                continue
            block = 1
            continue
        elif block == 1:
            return "zero"
        elif block == 2:
            if not (n == 1):
                block = 4
                continue
            block = 3
            continue
        elif block == 3:
            return "one"
        elif block == 4:
            return "many"


def Square():  # Square
    __module__ = __name__
    __qualname__ = "Square"
    __firstlineno__ = 22
    __classdict__ = locals()
    __init__ = Square___init__
    area = Square_area
    __static_attributes__ = ("side",)
    __classdictcell__ = __classdict__
    return None


def total(values):  # total
    double = total_double
    # total_genexpr is made with closure: (double,)
    return sum(total_genexpr(iter(values)))


# evens: not decompiled: PluginError: cannot be printed as Python yet: it handles exceptions, and Python's handlers are not followed yet


async def later(value):  # later
    return value


def Square___init__(self, side):  # Square.__init__
    self.side = side
    return None


def Square_area(self):  # Square.area
    return self.side * self.side


def total_double(value):  # total.<locals>.double
    return value * 2


def total_genexpr(implicit_0):  # total.<locals>.<genexpr>
    kept_stop = object()
    block = 0  # not structured yet: the blocks run by number
    while True:
        if block == 0:
            kept_0 = implicit_0
            block = 1
            continue
        elif block == 1:
            kept_1 = next(kept_0, kept_stop)
            if kept_1 is kept_stop:
                block = 3
                continue
            block = 2
            continue
        elif block == 2:
            value = kept_1
            yield double(value)
            block = 1
            continue
        elif block == 3:
            return None
