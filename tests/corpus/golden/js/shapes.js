function gcd(a, b) {
  while (b) {
    [a, b] = [b, a % b];
  }
  return a;
}
function classify(n) {
  if (n === 0)
    return "zero";
  else if (n === 1)
    return "one";
  return "many";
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
  const double = (value) => value * 2;
  let sum = 0;
  for (const value of values)
    sum += double(value);
  return sum;
}
function* evens(limit) {
  for (let n = 0; n < limit; n += 2)
    yield n;
}
async function later(value) {
  return await value;
}
setTimeout(() => console.log(`evens: ${[...evens(6)]}`), 0);
const square = new Square(gcd(12, 18));
console.log(classify(square.area() % 5), total([1, 2, 3]));
later(true).then(console.log);
