//! The files of a project until all of them are written.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::{fs, io, process};

/// A hidden folder inside the one for the project. Its files move to their
/// places once all of them are there, so nobody ever finds half a project.
pub struct Draft<'a> {
    folder: &'a Path,
    hidden: PathBuf,
    /// How many bytes may be written at most.
    most: Option<u64>,
    written: AtomicU64,
}

impl<'a> Draft<'a> {
    pub fn new(folder: &'a Path, most: Option<u64>) -> io::Result<Self> {
        let hidden = hidden_in(folder);
        // What has its name already is left of a process that is no more, or a
        // link to another folder. Of a link only the link goes.
        let _ = fs::remove_dir_all(&hidden);
        let made = fs::create_dir_all(folder).and_then(|()| fs::create_dir(&hidden));
        made.map_err(|error| about(folder, &error))?;
        Ok(Self {
            folder,
            hidden,
            most,
            written: AtomicU64::new(0),
        })
    }

    /// Write a file, and the folders it is in.
    pub fn put(&self, path: &str, text: impl AsRef<[u8]>) -> io::Result<()> {
        self.count(text.as_ref().len() as u64)?;
        let path = self.hidden.join(path);
        let folder = path.parent().map_or(Ok(()), fs::create_dir_all);
        let written = folder.and_then(|()| fs::write(&path, text));
        written.map_err(|error| about(&path, &error))
    }

    /// Count bytes before they are written, so that the limit holds.
    fn count(&self, bytes: u64) -> io::Result<()> {
        let all = self.written.fetch_add(bytes, Relaxed) + bytes;
        match self.most {
            Some(most) if all > most => Err(io::Error::new(
                io::ErrorKind::QuotaExceeded,
                format!("the C takes more than the {most} bytes that may be written"),
            )),
            _ => Ok(()),
        }
    }

    /// Put all files where they belong.
    pub fn finish(self) -> io::Result<()> {
        settle(&self.hidden, self.folder)
    }
}

impl Drop for Draft<'_> {
    fn drop(&mut self) {
        // What is still in there is of no use. If it can't be taken away, the
        // reason why there is no project says more than this would.
        let _ = fs::remove_dir_all(&self.hidden);
    }
}

/// Take away what this process has written into a folder so far. For a program
/// that ends in the middle of a project.
pub fn discard(folder: &Path) {
    let hidden = hidden_in(folder);
    // A thread that is still at work may put a file there while the others
    // are taken away.
    for _ in 0..100 {
        if fs::remove_dir_all(&hidden).is_ok() || !hidden.exists() {
            break;
        }
    }
}

/// Where the files are until all of them are written.
fn hidden_in(folder: &Path) -> PathBuf {
    folder.join(format!(".unfinished-{}", process::id()))
}

/// Move what is in a folder into another. What is there already stays, but
/// for files of the same names. A link in place of a folder may lead to any
/// other one: it is an error.
fn settle(from: &Path, to: &Path) -> io::Result<()> {
    let is_folder = |path: &Path| fs::symlink_metadata(path).is_ok_and(|found| found.is_dir());
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let (from, to) = (entry.path(), to.join(entry.file_name()));
        if is_folder(&from) && is_folder(&to) {
            settle(&from, &to)?;
        } else {
            fs::rename(&from, &to).map_err(|error| about(&to, &error))?;
        }
    }
    Ok(())
}

/// An error that says what it is about.
fn about(path: &Path, error: &io::Error) -> io::Error {
    io::Error::new(error.kind(), format!("{}: {error}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::Folder;

    fn names(folder: &Folder) -> Vec<String> {
        folder.files().into_iter().map(|(name, _)| name).collect()
    }

    #[test]
    fn files_are_in_their_places_once_all_are_written() {
        let folder = Folder::new("draft");
        for text in ["one", "two"] {
            let draft = Draft::new(folder.path(), Some(6)).unwrap();
            draft.put("src/a.c", text).unwrap();
            assert!(!folder.path().join("src/a.c").exists() || text == "two");
            draft.put(&format!("src/{text}.c"), text).unwrap();
            draft.finish().unwrap();
        }
        assert_eq!(names(&folder), ["src/a.c", "src/one.c", "src/two.c"]);
        assert_eq!(folder.files()[0].1, "two");
    }

    #[cfg(unix)]
    #[test]
    fn no_link_leads_out_of_the_folder() {
        let [folder, other] = ["draft-links", "draft-other"].map(Folder::new);
        fs::write(other.path().join("a.c"), "the user's").unwrap();
        for link in [folder.path().join("src"), hidden_in(folder.path())] {
            std::os::unix::fs::symlink(other.path(), link).unwrap();
        }
        let draft = Draft::new(folder.path(), None).unwrap();
        draft.put("src/a.c", "the program's").unwrap();
        let error = draft.finish().unwrap_err().to_string();
        assert!(error.contains("src: "), "{error}");
        let kept = ("a.c".to_owned(), "the user's".to_owned());
        assert_eq!(other.files(), [kept]);
    }

    #[test]
    fn nothing_is_left_of_a_project_that_takes_too_much() {
        let folder = Folder::new("draft-full");
        let draft = Draft::new(folder.path(), Some(5)).unwrap();
        draft.put("a.c", "12345").unwrap();
        let error = draft.put("b.c", "6").unwrap_err().to_string();
        assert!(error.contains("more than the 5 bytes"), "{error}");
        drop(draft);
        assert!(names(&folder).is_empty());
        assert!(!hidden_in(folder.path()).exists());
    }
}
