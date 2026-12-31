//! What two functions have to do with each other.

use crate::weights::LINKS;

/// The farthest that two functions with a link can be from each other.
pub(crate) const FAR: usize = 256;

/// The classes of distances, each as far as this: near functions are more
/// likely of one file, and what a link says depends on that.
pub(crate) const DISTANCES: [usize; 11] = [1, 2, 3, 5, 8, 13, 21, 34, 64, 128, FAR];

/// How many functions share a thing, in classes: what few share says more.
pub(crate) const USERS: [usize; 5] = [2, 5, 30, 300, 5000];

/// Both use the same data that can change, and none between them does. This and
/// each other kind that things can share has a row for each class of users.
pub(crate) const DATA: usize = 0;
/// Both use the same data that cannot change, and none between them does.
pub(crate) const CONSTANT: usize = 5;
/// Their data follows each other as they do. A row for each kind of data.
pub(crate) const UP: usize = 10;
/// Their data follows each other the other way round.
pub(crate) const DOWN: usize = 18;
/// They follow each other in a table of functions.
pub(crate) const TABLE: usize = 26;
/// One is the last of a table and the other the first of the next.
pub(crate) const UP_TABLE: usize = 27;
/// The same, where the first of the next table comes before in the program.
pub(crate) const DOWN_TABLE: usize = 28;
/// One uses the table that the other is in.
pub(crate) const OWN_TABLE: usize = 29;
/// They follow each other in the program, but not in one table.
pub(crate) const OTHER_TABLE: usize = 30;
/// One calls the other, which comes later. By how many call that one.
pub(crate) const LATER: usize = 31;
/// One calls the other, which comes earlier.
pub(crate) const EARLIER: usize = 36;
/// Both call the same function, and none between them does.
pub(crate) const BOTH: usize = 41;
/// The same function calls both, and none between them. By how many it calls.
pub(crate) const TOGETHER: usize = 46;
/// Both say the name of the same source file, and none between them says one.
pub(crate) const SAME_NAME: usize = 51;
/// They say the names of two source files.
pub(crate) const OTHER_NAME: usize = 52;
/// Both are of the same source file for sure. What is between them is too.
pub(crate) const SAME_SOURCE: usize = 53;
/// They are of two source files for sure.
pub(crate) const OTHER_SOURCE: usize = 54;
/// How many rows there are.
pub(crate) const ROWS: usize = 55;

/// The class of each distance, from one on.
const CLASSES: [u8; FAR] = {
    let mut classes = [0; FAR];
    let (mut back, mut class) = (0, 0);
    while back < FAR {
        if back + 1 > DISTANCES[class] {
            class += 1;
        }
        classes[back] = class as u8;
        back += 1;
    }
    classes
};

/// The class of so many users, or nothing where they are too many to say
/// anything.
pub(crate) fn users_class(users: usize) -> Option<usize> {
    USERS.iter().position(|most| users <= *most)
}

/// A link from a function to one before it.
#[derive(Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub(crate) struct Link {
    /// How many functions stand between the two.
    pub between: u8,
    /// The row and the class of the distance, as one number.
    pub cell: u16,
}

/// The links that are found on a walk through what is known of a program.
pub(crate) struct Found {
    /// Each with the place of the later function.
    pub links: Vec<(u32, Link)>,
    /// How many things each function shares with few others.
    pub few: Vec<f32>,
}

impl Found {
    pub fn new(functions: usize) -> Self {
        Self {
            links: Vec::new(),
            few: vec![0.0; functions],
        }
    }

    /// Link two functions, wherever that says something.
    pub fn join(&mut self, row: usize, one: u32, other: u32) {
        let between = one.abs_diff(other).wrapping_sub(1);
        let Some(class) = CLASSES.get(between as usize) else {
            return;
        };
        let class = usize::from(*class);
        if LINKS[row][class] != 0.0 {
            let link = Link {
                between: between as u8,
                cell: (row * DISTANCES.len() + class) as u16,
            };
            self.links.push((one.max(other), link));
        }
    }

    /// Keep each link once. Two functions that both call ten others are linked
    /// ten times, and this says little more than that they both call one.
    pub fn once(&mut self) {
        self.links.sort_unstable();
        self.links.dedup();
    }

    /// Link each of those who share a thing to the next. So many share it.
    pub fn share(&mut self, row: usize, users: usize, places: impl Iterator<Item = u32>) {
        let class = users_class(users);
        let mut before = None;
        for place in places {
            if (2..=30).contains(&users) {
                self.few[place as usize] += 1.0;
            }
            if let (Some(before), Some(class)) = (before.replace(place), class) {
                self.join(row + class, before, place);
            }
        }
    }
}

#[cfg(test)]
impl Found {
    /// The links: the earlier function, the later one, and the row.
    pub fn told(&self) -> Vec<(u32, u32, usize)> {
        let links = self.links.iter().map(|(later, link)| {
            let row = usize::from(link.cell) / DISTANCES.len();
            (later - u32::from(link.between) - 1, *later, row)
        });
        links.collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_link_has_its_row_and_its_distance() {
        let mut found = Found::new(300);
        for (one, other) in [(4, 4), (9, 8), (3, 259), (3, 260), (10, 14)] {
            found.join(TABLE, one, other);
        }
        let link = |between, class: usize| Link {
            between,
            cell: (TABLE * DISTANCES.len() + class) as u16,
        };
        assert_eq!(
            found.links,
            [(9, link(0, 0)), (259, link(255, 10)), (14, link(3, 3))]
        );
    }

    #[test]
    fn what_few_share_is_counted() {
        let mut found = Found::new(9);
        found.share(DATA, 3, [1, 4, 8].into_iter());
        found.share(DATA, 31, [1, 2].into_iter());
        found.share(DATA, 5001, [1, 3].into_iter());
        assert_eq!(found.few, [0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]);
        let wanted = [(1, 4, DATA + 1), (4, 8, DATA + 1), (1, 2, DATA + 3)];
        assert_eq!(found.told(), wanted);
    }
}
