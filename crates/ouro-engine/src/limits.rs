//! How much memory and storage a run may take.

use std::path::PathBuf;
use std::process::exit;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::{Condvar, Mutex};
use std::thread;
use std::time::Duration;

use bytesize::ByteSize;

use crate::project::discard;

/// The limits of a run, in bytes. None is no limit.
#[derive(Clone, Copy, Default, Debug)]
pub struct Limits {
    /// How much memory the whole process should hold. Fewer functions are
    /// made at the same time when it gets scarce. What one function alone
    /// needs is not held back: see [`end_above`].
    pub memory: Option<u64>,
    /// How much may be written.
    pub storage: Option<u64>,
}

/// Read a size in bytes, such as `8G` or `512MiB`.
///
/// # Errors
///
/// When it is none.
pub fn size(text: &str) -> Result<u64, String> {
    let size: Result<ByteSize, _> = text.parse();
    let size = size.map_err(|error| format!("`{text}` is no size such as 8G: {error}"))?;
    Ok(size.as_u64())
}

/// End this process with an error as soon as it holds more memory than this,
/// and leave nothing unfinished in the folder of the project.
pub fn end_above(most: u64, folder: Option<PathBuf>) {
    watch(most, move || {
        folder.as_deref().map(discard);
        let most = ByteSize(most).display().si();
        eprintln!("error: this program takes more than the {most} of memory that are allowed");
        exit(1);
    });
}

/// Call `then` once this process holds nearly as much memory as this, on a
/// thread of its own while all others go on.
fn watch(most: u64, then: impl FnOnce() + Send + 'static) {
    // What is taken between two looks has to fit as well.
    let nearly = most - most / 32;
    thread::spawn(move || {
        while held() < nearly {
            thread::sleep(Duration::from_millis(5));
        }
        then();
    });
}

/// How much memory this process holds. 0 where the system does not say.
fn held() -> u64 {
    memory_stats::memory_stats().map_or(0, |held| held.physical_mem as u64)
}

/// How much is kept as it is where nobody says how much memory there may be.
const UNTOLD: u64 = 4 << 30;

/// Where things are kept as they are until it is full.
pub(crate) struct Shelf {
    most: u64,
    taken: AtomicU64,
}

impl Shelf {
    /// It is full once the process holds about half of the memory that it may.
    pub fn new(most: Option<u64>) -> Self {
        Self {
            most: most.map_or(UNTOLD, |most| (most / 2).saturating_sub(held())),
            taken: AtomicU64::new(0),
        }
    }

    /// Whether there is still place for this many bytes. If so they have it.
    pub fn takes(&self, bytes: usize) -> bool {
        let bytes = bytes as u64;
        self.taken.fetch_add(bytes, Relaxed) + bytes <= self.most
    }
}

/// Where threads wait until there is memory for what they do.
pub(crate) struct Room {
    most: Option<u64>,
    at_work: Mutex<usize>,
    done: Condvar,
}

impl Room {
    pub fn new(most: Option<u64>) -> Self {
        Self {
            most,
            at_work: Mutex::new(0),
            done: Condvar::new(),
        }
    }

    /// Work once there is memory for it, or once nobody else is at work who
    /// could give any back.
    pub fn with<Given>(&self, work: impl FnOnce() -> Given) -> Given {
        let Some(most) = self.most else {
            return work();
        };
        let at_work = self.at_work.lock().unwrap();
        let is_scarce = |at_work: &mut usize| *at_work > 0 && held() > most / 4 * 3;
        *self.done.wait_while(at_work, is_scarce).unwrap() += 1;
        let given = work();
        *self.at_work.lock().unwrap() -= 1;
        self.done.notify_all();
        given
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
    use std::sync::mpsc;

    use super::*;

    /// The most threads that were at work at the same time.
    fn together(most: Option<u64>) -> usize {
        let (room, now, highest) = (Room::new(most), AtomicUsize::new(0), AtomicUsize::new(0));
        let work = || {
            highest.fetch_max(now.fetch_add(1, SeqCst) + 1, SeqCst);
            thread::sleep(Duration::from_millis(50));
            now.fetch_sub(1, SeqCst);
        };
        thread::scope(|scope| {
            let start = |_| scope.spawn(|| room.with(work));
            (0..4).for_each(|number| drop(start(number)));
        });
        highest.into_inner()
    }

    #[test]
    fn one_at_a_time_works_when_memory_is_scarce() {
        assert_eq!(together(Some(1)), 1);
        assert!(together(Some(u64::MAX)) > 1);
        assert!(together(None) > 1);
    }

    #[test]
    fn a_shelf_takes_what_half_of_the_memory_has_place_for() {
        // Here the least that any process holds is more than nothing.
        assert!(!Shelf::new(Some(1 << 10)).takes(1));
        let shelf = Shelf::new(Some(2 * held() + (1 << 30)));
        assert!(shelf.takes(1 << 20) && !shelf.takes(1 << 30));
        let shelf = Shelf::new(None);
        assert!(shelf.takes(3 << 30) && !shelf.takes(2 << 30));
    }

    #[test]
    fn who_watches_is_told_only_when_too_much_is_held() {
        let (tell, told) = mpsc::channel();
        watch(1, move || tell.send(()).unwrap());
        told.recv_timeout(Duration::from_secs(10)).unwrap();
        let (tell, told) = mpsc::channel::<()>();
        watch(u64::MAX, move || tell.send(()).unwrap());
        assert!(told.recv_timeout(Duration::from_millis(50)).is_err());
    }
}
