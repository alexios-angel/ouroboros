// Newer spellings that an older edition can say another way.

var greet = (name) => console.log(`hello ${name}!`);
var shape = {
  greet,
  area(w, h) {
    return w ** h;
  },
};
var power = 2;
power **= 0x4 | 1;
if (shape.area(power, 2)) greet("a" + "b");
else greet(`${power}`);
