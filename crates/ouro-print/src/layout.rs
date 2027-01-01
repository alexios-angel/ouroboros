//! How C defines a structure.

use std::fmt::Write as _;

use ouro_tree::{Layout, Part, Tree};

use crate::ty::Kinds;

/// Write what is in a structure. The bytes that nothing is known of are gaps,
/// but for those that C leaves before a field by itself.
pub fn write_layout(tree: &Tree, layout: &Layout, out: &mut String) {
    let kinds = Kinds {
        types: &tree.types,
        texts: &tree.texts,
    };
    // Writing to a string never fails.
    let _ = writeln!(out, "struct {} {{", tree.texts.get(layout.name));
    let is_packed = !layout.parts.iter().all(is_even);
    let mut fields = Fields {
        kinds,
        is_packed,
        depth: 1,
        out,
    };
    let end = fields.beside(&layout.parts, 0);
    // C has room after the last field where its widest would not be at a place
    // for it in the next one of an array.
    let widest = layout.parts.iter().map(even).max().filter(|_| !is_packed);
    let filled = end.next_multiple_of(widest.unwrap_or(1));
    if let Some(size) = layout.size.filter(|size| *size > filled) {
        fields.gap(end, size);
    }
    out.push_str(if is_packed {
        "} __attribute__((packed));\n"
    } else {
        "};\n"
    });
}

/// Writes the fields of a structure.
struct Fields<'a> {
    kinds: Kinds<'a>,
    is_packed: bool,
    /// How many braces they stand in.
    depth: usize,
    out: &'a mut String,
}

impl Fields<'_> {
    /// Write what lies side by side from a place on, each thing with all that
    /// lies in it. Gives where the last one ends.
    fn beside(&mut self, mut parts: &[Part], mut end: u32) -> u32 {
        while let Some((part, others)) = parts.split_first() {
            let is_left = !self.is_packed && end.next_multiple_of(even(part)) == part.place;
            if end < part.place && !is_left {
                self.gap(end, part.place);
            }
            end = part.end();
            let (inner, after) = others.split_at(others.partition_point(|one| one.place < end));
            self.shared(part, inner);
            parts = after;
        }
        end
    }

    /// Write one thing and all that lies in it.
    fn shared(&mut self, part: &Part, inner: &[Part]) {
        if inner.is_empty() {
            return self.field(part);
        }
        self.within("union {", |fields| {
            fields.field(part);
            fields.inside(part, inner);
        });
    }

    /// Write what lies in a thing that is in a union with it.
    fn inside(&mut self, part: &Part, mut inner: &[Part]) {
        // What begins there as well and has all the others in it needs no
        // `struct` around them.
        while let [first, others @ ..] = inner
            && first.place == part.place
            && others.iter().all(|one| one.place < first.end())
        {
            self.field(first);
            inner = others;
        }
        if !inner.is_empty() {
            self.within("struct {", |fields| {
                fields.beside(inner, part.place);
            });
        }
    }

    fn within(&mut self, begin: &str, write: impl FnOnce(&mut Self)) {
        self.line(|out| out.push_str(begin));
        self.depth += 1;
        write(self);
        self.depth -= 1;
        self.line(|out| out.push_str("};"));
    }

    fn field(&mut self, part: &Part) {
        let kinds = self.kinds;
        let name = kinds.texts.get(part.name);
        self.line(|out| {
            kinds.declare(out, part.ty, |out| out.push_str(name));
            out.push(';');
        });
    }

    fn gap(&mut self, start: u32, end: u32) {
        self.line(|out| {
            let _ = write!(out, "uint8_t gap_{start:x}[{}];", end - start);
        });
    }

    fn line(&mut self, write: impl FnOnce(&mut String)) {
        for _ in 0..self.depth {
            self.out.push_str("    ");
        }
        write(self.out);
        self.out.push('\n');
    }
}

/// Whether C can put a field where it is.
const fn is_even(part: &Part) -> bool {
    part.place.is_multiple_of(even(part))
}

/// What C has the place of a field be a multiple of. What is wider than its own
/// numbers may stand anywhere: `ouro.h` says so of its types.
const fn even(part: &Part) -> u32 {
    if part.width > 8 { 1 } else { part.width }
}

#[cfg(test)]
mod tests {
    use ouro_tree::{Ty, Type};

    use super::*;

    /// A structure of so many bytes with these in it, each at a place, by its
    /// type.
    fn written(parts: &[(u32, Ty)], size: Option<u32>) -> String {
        let mut tree = Tree::default();
        let node = tree.texts.add("node");
        let next = tree.types.add(Type::Struct(node));
        let next = tree.types.pointer(next);
        let parts = parts.iter().map(|(place, ty)| Part {
            place: *place,
            width: ty.bytes().unwrap_or(8),
            name: tree.texts.add(&format!("field_{place:x}")),
            ty: if *ty == Ty::VOID { next } else { *ty },
        });
        let layout = Layout {
            name: node,
            parts: parts.collect(),
            size,
        };
        let mut out = String::new();
        write_layout(&tree, &layout, &mut out);
        out
    }

    #[test]
    fn what_nothing_is_known_of_is_a_gap() {
        // C leaves the seven bytes before `field_20` by itself.
        let wanted = "\
struct node {
    uint8_t gap_0[8];
    uint64_t field_8;
    double field_10;
    uint8_t field_18;
    struct node *field_20;
    uint8_t gap_28[8];
    uint8_t field_30;
};
";
        let (byte, word, real) = (Ty::BYTE, Ty::unsigned(64), Ty::real(64));
        let parts = [
            (8, word),
            (16, real),
            (24, byte),
            (32, Ty::VOID),
            (48, byte),
        ];
        assert_eq!(written(&parts, None), wanted);
    }

    #[test]
    fn what_is_after_the_last_thing_is_a_gap_as_well() {
        let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
        let parts = [(0, word), (8, half)];
        let end = |size| {
            written(&parts, size)
                .split_off("struct node {\n    uint64_t field_0;\n    uint32_t field_8;\n".len())
        };
        assert_eq!(end(Some(24)), "    uint8_t gap_c[12];\n};\n");
        // C has as many bytes there by itself.
        assert_eq!(end(Some(16)), "};\n");
        assert_eq!(end(Some(12)), "};\n");
        let packed = written(&[(0, word), (9, half)], Some(14));
        assert!(packed.contains("gap_d[1];"), "{packed}");
    }

    #[test]
    fn what_lies_in_another_thing_stands_in_a_union_with_it() {
        let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
        let wanted = "\
struct node {
    uint8_t gap_0[8];
    union {
        uint64_t field_8;
        struct {
            uint8_t gap_8[4];
            union {
                uint32_t field_c;
                struct {
                    uint8_t gap_c[3];
                    uint8_t field_f;
                };
            };
        };
    };
    uint32_t field_10;
};
";
        let parts = [(8, word), (12, half), (15, Ty::BYTE), (16, half)];
        assert_eq!(written(&parts, None), wanted);
        // All that begins where the outer one does is in the same union.
        let wanted = "\
struct node {
    union {
        uint64_t field_0;
        uint32_t field_0;
        struct {
            uint8_t gap_0[3];
            uint8_t field_3;
        };
    };
    union {
        uint64_t field_8;
        struct {
            uint32_t field_8;
            uint32_t field_c;
        };
    };
};
";
        let first = [(0, word), (0, half), (3, Ty::BYTE)];
        let parts = [&first[..], &[(8, word), (8, half), (12, half)]].concat();
        assert_eq!(written(&parts, None), wanted);
    }

    #[test]
    fn what_no_number_of_c_can_be_at_is_packed() {
        let (word, wide) = (Ty::unsigned(32), Ty::unsigned(128));
        assert!(written(&[(0, word), (4, wide)], None).ends_with("\n};\n"));
        // Nothing is left out there, so every gap is told.
        let packed = written(&[(0, wide), (18, word), (24, word)], None);
        assert!(packed.ends_with("} __attribute__((packed));\n"));
        assert!(packed.contains("gap_16[2];"), "{packed}");
    }
}
