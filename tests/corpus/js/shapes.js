// A small program that exercises branches, a loop, a class, a nested
// function, calls, a string constant, constants built from pieces, and
// JavaScript's own ways of running things side by side: a timer, a generator
// and an async function.

function gcd(a, b) {
  while (b) {
    [a, b] = [b, a % b];
  }
  return a;
}

function classify(n) {
  if (n === 0) return "zero";
  else if (n === 1) return "one";
  return "ma" + "ny";
}

class Square {
  constructor(side) {
    this.side = side;
  }
  area() {
    return this.side ** 2;
  }
}

function total(values) {
  const double = (value) => value * (1 + 1);
  let sum = 0;
  for (const value of values) sum += double(value);
  return sum;
}

function* evens(limit) {
  for (let n = 0; n < limit; n += 2) yield n;
}

async function later(value) {
  return await value;
}

setTimeout(() => console.log(`evens: ${[...evens(3 * 2)]}`), 0);
const square = new Square(gcd(12, 18));
console.log(classify(square.area() % 5), total([1, 2, 3]));
later(!0).then(console.log);
