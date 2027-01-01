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
    let mut end: u32 = 0;
    for part in &layout.parts {
        let is_left = !is_packed && end.next_multiple_of(even(part)) == part.place;
        if end < part.place && !is_left {
            let _ = writeln!(out, "    uint8_t gap_{end:x}[{}];", part.place - end);
        }
        out.push_str("    ");
        kinds.declare(out, part.ty, |out| out.push_str(tree.texts.get(part.name)));
        out.push_str(";\n");
        end = part.place + part.width;
    }
    // C has room after the last field where its widest would not be at a place
    // for it in the next one of an array.
    let widest = layout.parts.iter().map(even).max().filter(|_| !is_packed);
    let filled = end.next_multiple_of(widest.unwrap_or(1));
    if let Some(size) = layout.size.filter(|size| *size > filled) {
        let _ = writeln!(out, "    uint8_t gap_{end:x}[{}];", size - end);
    }
    out.push_str(if is_packed {
        "} __attribute__((packed));\n"
    } else {
        "};\n"
    });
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
    fn what_no_number_of_c_can_be_at_is_packed() {
        let (word, wide) = (Ty::unsigned(32), Ty::unsigned(128));
        assert!(written(&[(0, word), (4, wide)], None).ends_with("\n};\n"));
        // Nothing is left out there, so every gap is told.
        let packed = written(&[(0, wide), (18, word), (24, word)], None);
        assert!(packed.ends_with("} __attribute__((packed));\n"));
        assert!(packed.contains("gap_16[2];"), "{packed}");
    }
}
