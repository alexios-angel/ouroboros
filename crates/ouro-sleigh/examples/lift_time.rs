//! Times the decoder alone, with no Python in the way.
//!
//! ```text
//! cargo run --release -p ouro-sleigh --example lift_time -- <image> <rows>
//! ```
//!
//! `tools/bench.py` measures the same work through Python; this says how much
//! of that time is the decoder's own.

use std::path::PathBuf;
use std::time::Instant;

use clap::Parser;
use ouro_sleigh::context::Context;
use ouro_sleigh::decoder::decode;
use ouro_sleigh::image::Image;

/// Time the decoder alone, with no Python in the way.
#[derive(Parser)]
struct Arguments {
    /// A language image, as `ouroboros.sleigh.image.flat` keeps it. Its last
    /// four bytes, a checksum, are dropped.
    image: PathBuf,
    /// The instructions: the context as eight bytes, then for each one its
    /// address as eight bytes, a length byte and that many bytes. All numbers
    /// are little-endian.
    rows: PathBuf,
}

/// One instruction to decode: where it sits, and its bytes with room to read past them.
struct Row {
    address: u64,
    data: Vec<u8>,
}

fn rows_of(file: &[u8]) -> (Context, Vec<Row>) {
    let number = |at: usize| u64::from_le_bytes(file[at..at + 8].try_into().expect("eight bytes"));
    let context = Context(number(0).into());
    let (mut at, mut rows) = (8, Vec::new());
    while at < file.len() {
        let length = usize::from(file[at + 8]);
        let mut data = file[at + 9..at + 9 + length].to_vec();
        data.extend([0; 16]);
        rows.push(Row {
            address: number(at),
            data,
        });
        at += 9 + length;
    }
    (context, rows)
}

fn main() {
    let Arguments { image, rows } = Arguments::parse();
    let image = std::fs::read(image).expect("the image can be read");
    let image = Image::parse(&image[..image.len() - 4]).expect("the image is whole");
    let (context, rows) = rows_of(&std::fs::read(rows).expect("the rows can be read"));

    // An instruction is decoded, lifted and dropped before the next, as a
    // caller does it. Decoding is also timed alone; the rest is the lifting.
    let mut best = [f64::INFINITY; 2];
    let mut ops = Vec::new();
    let (mut refused, mut emitted) = (0_usize, 0_usize);
    for _ in 0..7 {
        let began = Instant::now();
        refused = rows
            .iter()
            .filter(|row| decode(&image, &row.data, row.address, context).is_err())
            .count();
        best[0] = best[0].min(began.elapsed().as_secs_f64());

        let began = Instant::now();
        emitted = 0;
        for row in &rows {
            let Ok(instruction) = decode(&image, &row.data, row.address, context) else {
                continue;
            };
            if instruction
                .pcode(&image, &row.data, row.address, &mut ops)
                .is_ok()
            {
                emitted += ops.len();
            }
        }
        best[1] = best[1].min(began.elapsed().as_secs_f64());
    }
    #[expect(clippy::cast_precision_loss, reason = "a count far below 2^52")]
    let each = |seconds: f64| seconds / rows.len() as f64 * 1e9;
    println!(
        "{} instructions, {refused} refused, {emitted} operations",
        rows.len()
    );
    for (what, seconds) in [
        ("decode", best[0]),
        ("p-code", best[1] - best[0]),
        ("both", best[1]),
    ] {
        println!(
            "{what:6}  {:8.2} ms  {:6.0} ns each",
            seconds * 1e3,
            each(seconds)
        );
    }
}
