//! Finds functions by their addresses.

/// The functions by where they start.
///
/// The memory that they stand in is cut into fields of the same size, about
/// one for each function, so that few have to be looked at.
pub(crate) struct Starts<'a> {
    sorted: &'a [u64],
    /// The size of a field, as a power of two.
    shift: u32,
    /// The first function in each field or after it, and at the end how many
    /// functions there are.
    fields: Vec<u32>,
}

impl<'a> Starts<'a> {
    pub fn new(sorted: &'a [u64]) -> Self {
        let first = sorted.first().copied().unwrap_or_default();
        let span = sorted.last().map_or(0, |last| last - first);
        let mean = span / (sorted.len() as u64).max(1);
        let shift = mean.checked_ilog2().unwrap_or_default();
        let mut fields = Vec::new();
        for (number, start) in (0..).zip(sorted) {
            let field = ((start - first) >> shift) as usize;
            if field >= fields.len() {
                fields.resize(field + 1, number);
            }
        }
        fields.push(sorted.len() as u32);
        Self {
            sorted,
            shift,
            fields,
        }
    }

    /// The number of the function that starts at an address.
    pub fn number_at(&self, address: u64) -> Option<u32> {
        let within = address.checked_sub(*self.sorted.first()?)?;
        let field = (within >> self.shift) as usize;
        let from = *self.fields.get(field)?;
        let to = *self.fields.get(field + 1)?;
        let inside = &self.sorted[from as usize..to as usize];
        Some(from + inside.binary_search(&address).ok()? as u32)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_start_is_found_and_nothing_else() {
        let lists: [&[u64]; 5] = [
            &[],
            &[7],
            &[7, 8, 9, 10],
            &[16, 17, 40, 41, 42, 4096, u64::MAX - 1],
            &[0, 1000, 1001, 1002, 1003, 2000, u64::MAX],
        ];
        for list in lists {
            let starts = Starts::new(list);
            assert!(starts.fields.len() <= 2 * list.len() + 2);
            let near = list
                .iter()
                .flat_map(|start| [start.saturating_sub(1), *start, start.saturating_add(1)]);
            for address in near.chain([0, 5000, u64::MAX]) {
                let wanted = list.iter().position(|start| *start == address);
                assert_eq!(starts.number_at(address), wanted.map(|at| at as u32));
            }
        }
    }
}
