//! A slot is immutable after import. Only the single active.json commit point changes.
use crate::probe;
use anyhow::{Context, Result, bail, ensure};
use semver::Version;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
};
use tempfile::{Builder, NamedTempFile};

const EXE: &str = "FreehandOrca.exe";
const RUNTIME: &str = "FreehandRuntime/FreehandRuntime.exe";
const MANIFEST: &str = "release.json";
const INDEX: &str = "active.json";

fn tag(raw: &str) -> Result<String> {
    let v = raw.strip_prefix('v').unwrap_or(raw);
    let parsed = Version::parse(v).context("Invalid version; use v1.5.0 or v2.0.0-alpha.1")?;
    ensure!(
        parsed.build.is_empty()
            && v.len() <= 80
            && v == v.to_ascii_lowercase()
            && v == parsed.to_string(),
        "Unsupported version name"
    );
    Ok(format!("v{v}"))
}
fn regular(path: &Path, dir: bool) -> Result<()> {
    let m = fs::symlink_metadata(path).with_context(|| format!("Missing {}", path.display()))?;
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        ensure!(
            m.file_attributes() & 0x400 == 0,
            "Reparse point refused: {}",
            path.display()
        );
    }
    ensure!(
        if dir { m.is_dir() } else { m.is_file() },
        "Unexpected file type: {}",
        path.display()
    );
    Ok(())
}
fn digest(p: &Path) -> Result<String> {
    regular(p, false)?;
    let mut sha = Sha256::new();
    io::copy(&mut File::open(p)?, &mut sha)?;
    Ok(format!("{:x}", sha.finalize()))
}
fn small(p: &Path) -> Result<Vec<u8>> {
    regular(p, false)?;
    ensure!(
        fs::metadata(p)?.len() < 2 * 1024 * 1024,
        "Unexpected metadata size"
    );
    Ok(fs::read(p)?)
}
#[derive(Deserialize)]
struct Release {
    name: String,
    platform: String,
    version: String,
    file: String,
    sha256: String,
    #[serde(default)]
    files: BTreeMap<String, String>,
}
impl Release {
    fn load(dir: &Path, expected: Option<&str>) -> Result<(Self, String)> {
        regular(dir, true)?;
        let bytes = small(&dir.join(MANIFEST))?;
        let sha = format!("{:x}", Sha256::digest(&bytes));
        ensure!(
            expected.is_none_or(|pin| pin == sha),
            "Release manifest changed"
        );
        let mut r: Self = serde_json::from_slice(&bytes)?;
        ensure!(
            r.name == "FreehandOrca" && r.platform == "win-x64" && r.file == EXE,
            "Not a FreehandOrca Windows release"
        );
        let v = tag(&r.version)?;
        if r.files.is_empty() {
            ensure!(
                v.starts_with("v1."),
                "A multi-file release requires a complete files manifest"
            );
            r.files.insert(EXE.into(), r.sha256.clone());
        }
        ensure!(
            r.files.get(EXE) == Some(&r.sha256)
                && (v.starts_with("v1.") || r.files.contains_key(RUNTIME)),
            "Invalid executable set"
        );
        ensure!(r.files.len() <= 4096, "Too many files");
        for name in r.files.keys() {
            ensure!(
                (name == EXE || name.starts_with("FreehandRuntime/"))
                    && name.split('/').all(|c| !c.is_empty()
                        && !c.ends_with(['.', ' '])
                        && !c.contains([':', '\\', '\0'])),
                "Invalid manifest path"
            );
        }
        Ok((r, sha))
    }
    // Walk real directory entries, never construct a copy destination from an untrusted manifest path.
    fn inspect(&self, root: &Path, copy_to: Option<&Path>) -> Result<()> {
        let mut seen = 0;
        let mut dirs = vec![root.to_path_buf()];
        while let Some(dir) = dirs.pop() {
            regular(&dir, true)?;
            for e in fs::read_dir(dir)? {
                let p = e?.path();
                let rel = p.strip_prefix(root)?;
                let key = rel
                    .to_str()
                    .context("Non-Unicode release path")?
                    .replace('\\', "/");
                if key == MANIFEST || (copy_to.is_some() && key == "README.md") {
                    continue;
                }
                if p.is_dir() {
                    regular(&p, true)?;
                    let prefix = format!("{key}/");
                    ensure!(
                        self.files.keys().any(|f| f.starts_with(&prefix)),
                        "Unexpected package directory: {key}"
                    );
                    if let Some(dst) = copy_to {
                        fs::create_dir(dst.join(rel))?;
                    }
                    dirs.push(p);
                    continue;
                }
                let hash = self
                    .files
                    .get(&key)
                    .with_context(|| format!("Unlisted package file: {key}"))?;
                ensure!(digest(&p)? == *hash, "Integrity check failed: {key}");
                if let Some(dst) = copy_to {
                    fs::copy(&p, dst.join(rel))?;
                }
                seen += 1;
            }
        }
        ensure!(seen == self.files.len(), "Missing package files");
        Ok(())
    }
}
#[derive(Serialize, Deserialize, Default, Clone, PartialEq, Debug)]
pub struct State {
    pub active: Option<String>,
    pub previous: Option<String>,
    pub versions: BTreeMap<String, String>,
}
impl State {
    fn load(root: &Path) -> Result<Self> {
        let path = root.join(INDEX);
        if !path.try_exists()? {
            return Ok(Self::default());
        }
        let data: Self = serde_json::from_slice(&small(&path)?)?;
        for (id, hash) in &data.versions {
            ensure!(tag(id)? == *id && hash.len() == 64, "Bad registration")
        }
        for id in [data.active.as_ref(), data.previous.as_ref()]
            .into_iter()
            .flatten()
        {
            ensure!(
                data.versions.contains_key(id),
                "Unknown version in active state"
            )
        }
        Ok(data)
    }
    fn save(&self, root: &Path) -> Result<()> {
        let mut f = NamedTempFile::new_in(root)?;
        serde_json::to_writer_pretty(&mut f, self)?;
        f.write_all(b"\n")?;
        f.as_file().sync_all()?;
        f.persist(root.join(INDEX))
            .context("Could not atomically update active.json; original version kept")?;
        Ok(())
    }
}

pub struct Store {
    root: PathBuf,
    pub state: State,
}
impl Store {
    pub fn open(root: PathBuf) -> Result<Self> {
        let state = State::load(&root)?;
        Ok(Self { root, state })
    }
    fn slots(&self) -> PathBuf {
        self.root.join("versions")
    }
    fn slot(&self, id: &str, full: bool) -> Result<PathBuf> {
        let pin = self
            .state
            .versions
            .get(id)
            .with_context(|| format!("Version {id} not installed"))?;
        regular(&self.slots(), true)?;
        let slot = self.slots().join(id);
        let (rel, _) = Release::load(&slot, Some(pin))?;
        ensure!(tag(&rel.version)? == id, "Version mismatch");
        let exe = slot.join(EXE);
        if full {
            rel.inspect(&slot, None)?;
        } else {
            // Fast dispatch still pins both executable entry points. Full tree verification runs on every switch.
            ensure!(digest(&exe)? == rel.sha256, "Bridge executable changed");
            if let Some(hash) = rel.files.get(RUNTIME) {
                regular(&slot.join("FreehandRuntime"), true)?;
                ensure!(
                    digest(&slot.join(RUNTIME))? == *hash,
                    "Adapter executable changed"
                );
            }
        }
        Ok(exe)
    }
    pub fn current(&self) -> Result<PathBuf> {
        self.slot(
            self.state
                .active
                .as_deref()
                .context("No active release; deploy one first")?,
            false,
        )
    }
    fn import(&mut self, source: &Path) -> Result<String> {
        ensure!(source.is_absolute(), "Use an absolute local release path");
        #[cfg(windows)]
        ensure!(
            !source.to_string_lossy().starts_with(['/', '\\']),
            "Use a local drive"
        );
        let (r, pin) = Release::load(source, None)?;
        let id = tag(&r.version)?;
        let slots = self.slots();
        if !slots.try_exists()? {
            fs::create_dir(&slots)?;
        }
        regular(&slots, true)?;
        let dest = slots.join(&id);
        if let Some(existing) = self.state.versions.get(&id) {
            ensure!(
                existing == &pin,
                "Already installed with different contents; publish under a new version"
            );
        }
        if dest.try_exists()? {
            // Also recovers a complete slot left behind if a process died before publishing active.json.
            r.inspect(source, None)?;
            let (present, _) = Release::load(&dest, Some(&pin))?;
            present.inspect(&dest, None)?;
        } else {
            let tmp = Builder::new().prefix(".staging-").tempdir_in(&slots)?;
            r.inspect(source, Some(tmp.path()))?;
            fs::copy(source.join(MANIFEST), tmp.path().join(MANIFEST))?;
            let (copied, _) = Release::load(tmp.path(), Some(&pin))?;
            copied.inspect(tmp.path(), None)?;
            probe::smoke(&tmp.path().join(EXE), &id)?;
            fs::rename(tmp.path(), &dest)?;
        }
        self.state.versions.insert(id.clone(), pin);
        Ok(id)
    }
    pub fn change(&mut self, op: &str, arg: Option<&str>) -> Result<()> {
        let lock = self.root.join("deploy.lock");
        if lock.try_exists()? {
            regular(&lock, false)?;
        }
        let file = File::options()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&lock)?;
        file.try_lock().context("Another deployment is running")?;
        self.state = State::load(&self.root)?;
        let before = self.state.clone();
        let argument = || arg.context("Missing version or release directory");
        let id = match op {
            "deploy" | "install" => self.import(Path::new(argument()?))?,
            "use" => tag(argument()?)?,
            "rollback" => self.state.previous.clone().context("No previous version")?,
            "verify" => match arg {
                Some(v) => tag(v)?,
                None => self.state.active.clone().context("No active version")?,
            },
            _ => bail!("Unknown manager operation"),
        };
        let exe = self.slot(&id, true)?;
        probe::smoke(&exe, &id)?;
        if !matches!(op, "verify" | "install") && self.state.active.as_ref() != Some(&id) {
            self.state.previous = self.state.active.replace(id);
        }
        if self.state != before {
            self.state.save(&self.root)?;
        }
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn names() {
        for s in ["../1.0.0", "v1.0.0/../../", "1.0.0+build", "v3", "v1.2.3.X"] {
            assert!(tag(s).is_err())
        }
        assert_eq!(tag("2.0.0-alpha.1").unwrap(), "v2.0.0-alpha.1");
    }
}
