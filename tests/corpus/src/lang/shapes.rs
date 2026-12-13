// A small Rust program: a trait object, a slice and a path that panics.
use std::env;

trait Shape {
    fn area(&self) -> u32;
}

struct Square(u32);
struct Strip(u32, u32);

impl Shape for Square {
    fn area(&self) -> u32 {
        self.0 * self.0
    }
}

impl Shape for Strip {
    fn area(&self) -> u32 {
        self.0 * self.1
    }
}

fn total(sides: &[u32]) -> u32 {
    sides.iter().sum()
}

fn main() {
    let n: u32 = env::args().nth(1).map(|text| text.parse().expect("a number")).unwrap_or(3);
    let shapes: [Box<dyn Shape>; 2] = [Box::new(Square(n)), Box::new(Strip(n, 2))];
    let sides = [n, n + 1, n + 2];
    let pick = sides[(n as usize) % 4];
    println!("{} {} {}", shapes[0].area().max(shapes[1].area()), total(&sides), pick);
}
