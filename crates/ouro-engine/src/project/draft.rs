//! The files of a project until all of them are written.

use std::path::{Path, PathBuf};
use std::{fs, io, process};

use crate::limits::Shelf;

/// A hidden folder inside the one for the project. Its files move to their
/// places once all of them are there, so nobody ever finds half a project.
pub struct Draft<'a> {
    folder: &'a Path,
    hidden: PathBuf,
    /// Whether the folder for the project was not there before.
    is_new: bool,
    /// Place for the bytes that are written.
    written: Shelf,
    /// The same place for what was made for it. Who finds none makes no more,
    /// and then nothing can be written.
    pub made: Shelf,
}

impl<'a> Draft<'a> {
    /// One that may have so many bytes at most.
    pub fn new(folder: &'a Path, most: u64) -> io::Result<Self> {
        let hidden = hidden_in(folder);
        // What has its name already is left of a process that is no more, or a
        // link to another folder. Of a link only the link goes.
        let _ = fs::remove_dir_all(&hidden);
        let is_new = fs::symlink_metadata(folder).is_err();
        let made = fs::create_dir_all(folder).and_then(|()| fs::create_dir(&hidden));
        made.map_err(|error| about(folder, &error))?;
        Ok(Self {
            folder,
            hidden,
            is_new,
            written: Shelf::new(most),
            made: Shelf::new(most),
        })
    }

    /// Write a file, and the folders it is in. Most often those are there, and
    /// to ask for them first would keep all who write beside this one waiting.
    pub fn put(&self, path: &str, text: impl AsRef<[u8]>) -> io::Result<()> {
        self.count(text.as_ref().len())?;
        let path = self.hidden.join(path);
        let write = || fs::write(&path, &text);
        let written = write().or_else(|error| match error.kind() {
            io::ErrorKind::NotFound => {
                path.parent().map_or(Ok(()), fs::create_dir_all)?;
                write()
            }
            _ => Err(error),
        });
        written.map_err(|error| about(&path, &error))
    }

    /// Count bytes before they are written, so that the limit holds.
    fn count(&self, bytes: usize) -> io::Result<()> {
        if self.written.takes(bytes) && self.made.takes(0) {
            return Ok(());
        }
        let most = self.written.most;
        Err(io::Error::new(
            io::ErrorKind::QuotaExceeded,
            format!(
                "the C takes more than the {most} bytes that may be written: \
                 `--storage` allows more"
            ),
        ))
    }

    /// Put all files where they belong.
    pub fn finish(self) -> io::Result<()> {
        if self.is_new && self.takes_over() {
            return Ok(());
        }
        settle(&self.hidden, self.folder)
    }

    /// Put the hidden folder in the place of the one that it is in. However many
    /// files there are, that is done at once. If somebody else has put anything
    /// there, it does not work, and all is as before.
    fn takes_over(&self) -> bool {
        let name = self.hidden.file_name().unwrap_or_default();
        let beside = self.folder.with_file_name(name);
        let moved = |from: &Path, to: &Path| fs::rename(from, to).is_ok();
        if !moved(&self.hidden, &beside) {
            return false;
        }
        let is_done = moved(&beside, self.folder);
        if !is_done {
            moved(&beside, &self.hidden);
        }
        is_done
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
            let draft = Draft::new(folder.path(), 6).unwrap();
            draft.put("src/a.c", text).unwrap();
            assert!(!folder.path().join("src/a.c").exists() || text == "two");
            draft.put(&format!("src/{text}.c"), text).unwrap();
            draft.finish().unwrap();
        }
        assert_eq!(names(&folder), ["src/a.c", "src/one.c", "src/two.c"]);
        assert_eq!(folder.files()[0].1, "two");
    }

    /// Write a file into a folder that is not there yet. Meanwhile somebody else
    /// may put one there. Say whether it is the hidden folder now.
    #[cfg(unix)]
    fn is_taken_over(all: &Folder, others: Option<&str>) -> bool {
        use std::os::unix::fs::MetadataExt;
        let number = |path: &Path| fs::metadata(path).unwrap().ino();
        let folder = all.path().join("new");
        let draft = Draft::new(&folder, u64::MAX).unwrap();
        draft.put("src/a.c", "ours").unwrap();
        if let Some(name) = others {
            fs::write(folder.join(name), "theirs").unwrap();
        }
        let hidden = number(&draft.hidden);
        draft.finish().unwrap();
        number(&folder) == hidden
    }

    #[cfg(unix)]
    #[test]
    fn a_new_folder_has_all_files_at_once() {
        let all = Folder::new("draft-new");
        let new = all.path().join("new");
        assert!(is_taken_over(&all, None));
        assert_eq!(names(&all), ["new/src/a.c"]);
        fs::remove_dir_all(&new).unwrap();
        assert!(!is_taken_over(&all, Some("b.c")));
        assert_eq!(names(&all), ["new/b.c", "new/src/a.c"]);
        // One that was there stays, as its owner says who may look into it.
        fs::remove_dir_all(&new).unwrap();
        fs::create_dir(&new).unwrap();
        assert!(!is_taken_over(&all, None));
        assert_eq!(names(&all), ["new/src/a.c"]);
        assert_eq!(fs::read_dir(all.path()).unwrap().count(), 1);
    }

    #[cfg(unix)]
    #[test]
    fn no_link_leads_out_of_the_folder() {
        let [folder, other] = ["draft-links", "draft-other"].map(Folder::new);
        fs::write(other.path().join("a.c"), "the user's").unwrap();
        for link in [folder.path().join("src"), hidden_in(folder.path())] {
            std::os::unix::fs::symlink(other.path(), link).unwrap();
        }
        let draft = Draft::new(folder.path(), u64::MAX).unwrap();
        draft.put("src/a.c", "the program's").unwrap();
        let error = draft.finish().unwrap_err().to_string();
        assert!(error.contains("src: "), "{error}");
        let kept = ("a.c".to_owned(), "the user's".to_owned());
        assert_eq!(other.files(), [kept]);
    }

    #[test]
    fn nothing_is_left_of_a_project_that_takes_too_much() {
        let folder = Folder::new("draft-full");
        let draft = Draft::new(folder.path(), 5).unwrap();
        draft.put("a.c", "12345").unwrap();
        let error = draft.put("b.c", "6").unwrap_err().to_string();
        assert!(error.contains("more than the 5 bytes"), "{error}");
        drop(draft);
        assert!(names(&folder).is_empty());
        assert!(!hidden_in(folder.path()).exists());
    }

    #[test]
    fn nothing_is_written_once_too_much_was_made() {
        let folder = Folder::new("draft-made");
        let draft = Draft::new(folder.path(), 5).unwrap();
        assert!(draft.made.takes(5));
        draft.put("a.c", "1").unwrap();
        assert!(!draft.made.takes(1));
        assert!(draft.put("b.c", "2").is_err());
    }
}
