//! Routing metadata only. Neither model discovery nor this crate needs any login material.
use crate::journal::read;
use anyhow::{Context, Result, ensure};
use serde::Deserialize;
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
};

#[derive(Deserialize)]
struct Registry {
    version: u32,
    default: String,
    profiles: Vec<Profile>,
}
#[derive(Deserialize)]
struct Profile {
    key: String,
    slug: String,
    name: String,
    enabled: bool,
    model: String,
}
#[derive(Clone, Debug)]
pub struct Route {
    pub key: Option<String>,
    pub name: String,
    pub raw: String,
    pub id: String,
    pub home: PathBuf,
}
impl Route {
    pub fn check(&self) -> Result<()> {
        ensure!(
            self.home.is_dir() && dunce::canonicalize(&self.home)? == self.home,
            "Account home is unavailable or redirected"
        );
        if self.key.is_some() {
            let cfg = self.home.join("config.json");
            ensure!(
                dunce::canonicalize(&cfg)? == cfg && read(&cfg)?["model"] == self.raw,
                "Account configuration has changed; recheck the account"
            );
        }
        Ok(())
    }
    fn owns(&self, path: &Path) -> bool {
        path.parent() == Some(self.home.join("orca-bridge/sessions").as_path())
    }
}
pub struct Catalog {
    pub routes: Vec<Route>,
}
impl Catalog {
    pub fn read(base: &Path) -> Result<Self> {
        let cfg = read(&base.join("config.json"))?;
        let raw = cfg["model"]
            .as_str()
            .context("Select a model in Freehand first")?
            .to_string();
        let mut routes = vec![Route {
            key: None,
            name: "desktop".to_owned(),
            raw: raw.clone(),
            id: raw.clone(),
            home: base.into(),
        }];
        let path = base.join("orca-bridge/accounts.json");
        if path.try_exists()? {
            ensure!(
                dunce::canonicalize(&path)? == path && path.metadata()?.len() <= 262144,
                "Invalid account registry path"
            );
            let reg: Registry = serde_json::from_value(read(&path)?)?;
            ensure!(
                reg.version == 1 && reg.profiles.len() <= 64,
                "Unsupported account registry"
            );
            let mut ids = HashSet::from([raw]);
            let mut keys = HashSet::new();
            for p in reg.profiles.into_iter().filter(|p| p.enabled) {
                ensure!(
                    p.key.len() == 32
                        && p.key
                            .bytes()
                            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                        && keys.insert(p.key.clone()),
                    "Invalid or duplicate account key"
                );
                ensure!(
                    !p.slug.is_empty()
                        && p.slug.len() <= 32
                        && p.slug
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
                        && !p.model.is_empty()
                        && p.model.len() <= 96
                        && p.model
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b".-_".contains(&b))
                        && p.name.chars().count() <= 32
                        && !p.name.chars().any(char::is_control),
                    "Invalid account metadata"
                );
                let id = format!("acct-{}-{}", p.slug, p.model);
                ensure!(ids.insert(id.clone()), "Duplicate account model ID");
                let home = base.join("orca-bridge/accounts").join(&p.key);
                routes.push(Route {
                    key: Some(p.key),
                    name: p.name,
                    id,
                    raw: p.model,
                    home,
                });
            }
            let index = routes
                .iter()
                .position(|r| r.key.as_deref().unwrap_or("desktop") == reg.default)
                .context("Default account unavailable; run account use desktop to reset")?;
            routes[..=index].rotate_right(1);
        }
        Ok(Self { routes })
    }
    pub fn select(&self, requested: Option<&str>, path: Option<&Path>) -> Result<Route> {
        let selected = requested.map(|s| s.strip_prefix("freehand/").unwrap_or(s));
        let route = if let Some(path) = path {
            self.routes
                .iter()
                .find(|r| r.owns(path))
                .context("Account unavailable or invalid session path")?
        } else if let Some(id) = selected {
            self.routes
                .iter()
                .find(|r| r.id == id)
                .context("Unknown or disabled Freehand account/model")?
        } else {
            &self.routes[0]
        };
        if route.key.is_some() || path.is_none() {
            ensure!(
                selected.is_none_or(|s| route.id == s),
                "This chat is bound to another account. Start a new chat."
            );
        }
        route.check()?;
        Ok(route.clone())
    }
}
