// A small C++ program: a class with a virtual method, a template and an exception.
#include <cstdio>
#include <cstdlib>
#include <stdexcept>

struct Shape {
    virtual ~Shape() = default;
    virtual int area() const = 0;
};

struct Square : Shape {
    int side;
    explicit Square(int s) : side(s) {}
    int area() const override { return side * side; }
};

struct Strip : Shape {
    int width, height;
    Strip(int w, int h) : width(w), height(h) {}
    int area() const override { return width * height; }
};

template <typename T> T largest(T a, T b) { return a < b ? b : a; }

static int checked(int n) {
    if (n < 0) throw std::out_of_range("negative side");
    return n;
}

int main(int count, char **words) {
    int n = count > 1 ? std::atoi(words[1]) : 3;
    try {
        Square square(checked(n));
        Strip strip(n, 2);
        const Shape *bigger = &square;
        if (square.area() < strip.area()) bigger = &strip;
        std::printf("%d %d\n", bigger->area(), largest(square.area(), strip.area()));
    } catch (const std::out_of_range &problem) {
        std::printf("refused: %s\n", problem.what());
        return 1;
    }
    return 0;
}
