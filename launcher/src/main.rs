mod child;
mod probe;
mod store;
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{
    env,
    ffi::OsString,
    fs,
    io::{BufRead, BufReader},
    path::Path,
    process,
};
use store::Store;

fn session_id(file: &Path) -> Option<String> {
    let mut result = None;
    for line in BufReader::new(fs::File::open(file).ok()?).split(b'\n') {
        let Ok(raw) = line else { break };
        const BRIDGE: &[u8] = b"freehand.orca.v1";
        if raw.len() > 4096 || !raw.windows(BRIDGE.len()).any(|w| w == BRIDGE) {
            continue;
        }
        let Ok(row) = serde_json::from_slice::<Value>(&raw) else {
            continue;
        };
        if row["type"] != "custom" || row["customType"] != "freehand.orca.v1" {
            continue;
        }
        if let Some(id) = row["data"]["id"].as_str()
            && id.len() == 22
            && id.bytes().enumerate().all(|(i, c)| match i {
                8 | 15 => c == b'-',
                16..=21 => c.is_ascii_hexdigit(),
                _ => c.is_ascii_digit(),
            })
        {
            result = Some(id.into());
        }
    }
    result
}
fn sessions() -> Result<Value> {
    let home = env::var_os("FREEHAND_HOME")
        .filter(|s| !s.is_empty())
        .map(std::path::PathBuf::from)
        .or_else(|| env::home_dir().map(|d| d.join(".freehand")))
        .context("No Freehand home")?;
    let journals = home.join("orca-bridge").join("sessions");
    let native = home.join("sessions");
    let mut entries = Vec::new();
    if journals.try_exists()? {
        for item in fs::read_dir(&journals)? {
            let e = item?;
            let p = e.path();
            if !e.file_type()?.is_file() || p.extension().is_none_or(|ext| ext != "jsonl") {
                continue;
            }
            let sid = session_id(&p);
            let transcript = sid.as_ref().map(|s| native.join(s).join("transcript.json"));
            entries.push((e.metadata()?.modified()?,json!({"journal":p,"freehandId":sid,"transcript":transcript,"exists":transcript.is_some_and(|file|file.is_file())})));
        }
    }
    entries.sort_by_key(|(t, _)| std::cmp::Reverse(*t));
    Ok(
        json!({"journals":journals,"native":native,"sessions":entries.into_iter().map(|(_,v)|v).collect::<Vec<_>>() }),
    )
}
fn management(op: &str, args: &[OsString], mut store: Store) -> Result<Value> {
    let vals: Vec<_> = args
        .iter()
        .skip(1)
        .filter(|v| *v != "--json")
        .map(|s| s.to_str().context("Invalid argument"))
        .collect::<Result<_>>()?;
    let expected = match op {
        "deploy" | "install" | "use" => 1..=1,
        "verify" => 0..=1,
        _ => 0..=0,
    };
    ensure!(expected.contains(&vals.len()), "Invalid arguments for {op}");
    match op {
        "session-paths" => return sessions(),
        "versions" => {}
        _ => store.change(op, vals.first().copied())?,
    }
    Ok(
        json!({"ok":true,"action":op,"active":store.state.active,"previous":store.state.previous,"versions":store.state.versions.keys().collect::<Vec<_>>(),"launcher":env!("CARGO_PKG_VERSION")}),
    )
}
fn run() -> Result<i32> {
    let args: Vec<OsString> = env::args_os().skip(1).collect();
    let exe = dunce::canonicalize(env::current_exe()?)?;
    let store = Store::open(exe.parent().context("No launcher directory")?.to_path_buf())?;
    if let Some(
        op @ ("versions" | "install" | "deploy" | "use" | "rollback" | "verify" | "session-paths"),
    ) = args.first().and_then(|v| v.to_str())
    {
        let output = management(op, &args, store)?;
        if args.iter().any(|a| a == "--json") {
            println!("{output}")
        } else {
            println!("{}", serde_json::to_string_pretty(&output)?)
        };
        return Ok(0);
    }
    let mut proc = child::command(&store.current()?).args(args).spawn()?;
    let _guard = child::guard(&proc).inspect_err(|_| {
        let _ = proc.kill();
        let _ = proc.wait();
    })?;
    Ok(proc.wait()?.code().unwrap_or(1))
}
fn main() {
    match run() {
        Ok(code) => process::exit(code),
        Err(err) => {
            eprintln!("FreehandOrca launcher: {err:#}");
            process::exit(1)
        }
    }
}
