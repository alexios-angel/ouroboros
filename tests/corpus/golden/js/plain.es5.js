var greet = function (name) {
  return console.log("hello " + name + "!");
};
var shape = {
  greet: greet,
  area: function (w, h) {
    return Math.pow(w, h);
  }
};
var power = 2;
power = Math.pow(power, 5);
if (shape.area(power, 2))
  greet("ab");
else
  greet("" + power);
