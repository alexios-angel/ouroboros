//! Things that belong to numbers.

/// For each number from zero on, the things that belong to it. All are kept in
/// one piece.
pub(crate) struct Groups<T> {
    /// Where the things of each number begin, and at the end how many there
    /// are of all.
    from: Vec<u32>,
    things: Vec<T>,
}

impl<T: Copy + Default> Groups<T> {
    /// Sort things by the numbers they belong to. Those of one number stay in
    /// their order.
    pub fn of(numbers: usize, things: impl Iterator<Item = (u32, T)> + Clone) -> Self {
        let mut from = vec![0; numbers + 1];
        for (number, _) in things.clone() {
            from[number as usize + 1] += 1;
        }
        for number in 0..numbers {
            from[number + 1] += from[number];
        }
        let mut sorted = vec![T::default(); from[numbers] as usize];
        let mut next = from.clone();
        for (number, thing) in things {
            let place = &mut next[number as usize];
            sorted[*place as usize] = thing;
            *place += 1;
        }
        Self {
            from,
            things: sorted,
        }
    }

    /// How many numbers there are.
    pub const fn len(&self) -> usize {
        self.from.len() - 1
    }

    /// The things of a number.
    pub fn at(&self, number: usize) -> &[T] {
        &self.things[self.from[number] as usize..self.from[number + 1] as usize]
    }
}

impl<T: Copy + Default + Ord> Groups<T> {
    /// Sort the things of each number.
    pub fn sorted(mut self) -> Self {
        for group in self.from.windows(2) {
            self.things[group[0] as usize..group[1] as usize].sort_unstable();
        }
        self
    }

    /// The same with more things, all of them sorted. These are sorted here,
    /// and what a number has already is not added again.
    pub fn with(&self, more: &[(u32, T)]) -> Self {
        let is_new = |(number, thing): &&(u32, T)| {
            let own = self.at(*number as usize);
            own.binary_search(thing).is_err()
        };
        let more = more.iter().filter(is_new).copied();
        let own = (0..self.len()).flat_map(|number| {
            let things = self.at(number).iter();
            things.map(move |thing| (number as u32, *thing))
        });
        Self::of(self.len(), own.chain(more)).sorted()
    }
}

impl Groups<u32> {
    /// The other way round: for each thing, the numbers that have it, sorted.
    pub fn turned(&self) -> Self {
        let pairs = (0..self.len()).flat_map(|number| {
            let things = self.at(number).iter();
            things.map(move |thing| (*thing, number as u32))
        });
        Self::of(self.len(), pairs)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn things_stand_with_their_numbers() {
        let things = [(2, 'b'), (0, 'z'), (2, 'a'), (3, 'c')];
        let groups = Groups::of(5, things.into_iter());
        let all: Vec<&[char]> = (0..5).map(|number| groups.at(number)).collect();
        assert_eq!(all, [&['z'][..], &[], &['b', 'a'], &['c'], &[]]);
        assert_eq!(groups.len(), 5);
        let groups = groups.sorted();
        assert_eq!(groups.at(2), ['a', 'b']);
        let more = groups.with(&[(2, 'b'), (1, 'd'), (2, 'a'), (2, '_')]);
        assert_eq!([more.at(1), more.at(2)], [&['d'][..], &['_', 'a', 'b']]);
    }

    #[test]
    fn groups_can_be_turned_round() {
        let groups = Groups::of(4, [(3, 0), (1, 2), (0, 2), (3, 2)].into_iter()).turned();
        let all: Vec<&[u32]> = (0..4).map(|number| groups.at(number)).collect();
        assert_eq!(all, [&[3][..], &[], &[0, 1, 3], &[]]);
    }
}
