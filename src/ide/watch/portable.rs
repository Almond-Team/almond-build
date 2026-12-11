use super::{Change, Result, ignored};
use notify::{Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, TrySendError};
use std::time::Duration;

pub(super) struct Watch {
    root: PathBuf,
    events: Receiver<notify::Result<Event>>,
    overflow: Arc<AtomicBool>,
    _watcher: RecommendedWatcher,
}

impl Watch {
    pub fn new(root: &Path) -> Result<Self> {
        let (sender, events) = mpsc::sync_channel(64);
        let overflow = Arc::new(AtomicBool::new(false));
        let overflow_signal = overflow.clone();
        let mut watcher = notify::recommended_watcher(move |event| {
            if matches!(sender.try_send(event), Err(TrySendError::Full(_))) {
                overflow_signal.store(true, Ordering::Release);
            }
        })?;
        watcher.watch(root, RecursiveMode::Recursive)?;
        Ok(Self {
            root: root.to_owned(),
            events,
            overflow,
            _watcher: watcher,
        })
    }

    pub fn wait(&self, timeout: Duration) -> Result<Option<Change>> {
        match self.events.recv_timeout(timeout) {
            Ok(event) => Ok(Some(Change {
                rescan: self.overflow.swap(false, Ordering::AcqRel)
                    || event.as_ref().map_or(true, Event::need_rescan),
                relevant: event.as_ref().is_ok_and(|event| {
                    !matches!(event.kind, EventKind::Access(_))
                        && (event.paths.is_empty()
                            || event.paths.iter().any(|path| {
                                path.strip_prefix(&self.root)
                                    .is_ok_and(|path| !ignored(path))
                            }))
                }),
            })),
            Err(RecvTimeoutError::Timeout) => Ok(None),
            Err(RecvTimeoutError::Disconnected) => {
                Err("IDE watch stopped receiving filesystem events".into())
            }
        }
    }
}
