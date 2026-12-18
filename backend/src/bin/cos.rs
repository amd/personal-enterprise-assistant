// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use clap::{Parser, Subcommand};
use cos_backend::{
    storage,
    tasks::{self, Action, TaskError},
};
use rusqlite::Connection;
use std::{env, error::Error, path::PathBuf, process::ExitCode};
use unicode_width::UnicodeWidthStr;

#[derive(Parser)]
enum Command {
    Version,
    #[command(subcommand)]
    Db(Database),
    #[command(subcommand)]
    Tasks(Task),
}

#[derive(Subcommand)]
enum Database {
    Migrate,
    Status,
}

#[derive(Subcommand)]
enum Task {
    List {
        #[arg(long, default_value_t = 20)]
        limit: i64,
        #[arg(long)]
        all: bool,
    },
    Edit {
        key: String,
        #[arg(long, default_value = "title")]
        field: String,
        #[arg(long)]
        value: String,
    },
    Done {
        key: String,
    },
    Dismiss {
        key: String,
    },
    History {
        key: String,
    },
}

fn main() -> Result<ExitCode, Box<dyn Error>> {
    let command = Command::parse();
    if matches!(command, Command::Version) {
        println!("chief-of-staff {}", env!("CARGO_PKG_VERSION"));
        return Ok(ExitCode::SUCCESS);
    }
    // Until installed launchers are migrated, require an explicitly isolated data directory.
    let directory = PathBuf::from(env::var("COS_DATA_DIR")?);
    std::fs::create_dir_all(&directory)?;
    let mut conn = storage::open(&directory.join("cos-v2.db"))?;
    match command {
        Command::Version => unreachable!(),
        Command::Db(Database::Migrate) => {
            let applied = storage::migrate(&mut conn)?;
            for (version, name) in &applied {
                println!("  applied {version:03} {name}");
            }
            if applied.is_empty() {
                println!("Schema is up to date.");
            } else {
                println!("Applied {} migration(s).", applied.len());
            }
        }
        Command::Db(Database::Status) => {
            let mut rows = vec![["version", "name", "state"].map(String::from)];
            for (version, name, applied) in storage::status(&conn)? {
                rows.push([
                    format!("{version:03}"),
                    name.into(),
                    if applied { "applied" } else { "pending" }.into(),
                ]);
            }
            table(&directory.join("cos-v2.db").to_string_lossy(), &rows);
        }
        Command::Tasks(Task::List { limit, all }) => list(&conn, limit, all)?,
        Command::Tasks(Task::History { key }) => {
            let keys = tasks::matching_keys(&conn, &key)?;
            let [id] = keys.as_slice() else {
                println!("'{key}' matches {} tasks.", keys.len());
                return Ok(ExitCode::FAILURE);
            };
            let mut rows = vec![["when", "actor", "field", "old", "new"].map(String::from)];
            for entry in tasks::history(&conn, id)? {
                let text = |field: &str, width| {
                    entry[field]
                        .as_str()
                        .filter(|value| !value.is_empty())
                        .unwrap_or("-")
                        .chars()
                        .take(width)
                        .collect::<String>()
                };
                rows.push([
                    entry["at"]
                        .as_str()
                        .unwrap_or("")
                        .chars()
                        .take(19)
                        .collect(),
                    text("actor", usize::MAX),
                    text("field", usize::MAX),
                    text("old_value", 24),
                    text("new_value", 24),
                ]);
            }
            table("history", &rows);
        }
        Command::Tasks(task) => {
            let (key, verb, action) = match task {
                Task::Edit { key, field, value } => {
                    (key, "Edited", Action::Edit(field, value.into()))
                }
                Task::Done { key } => (key, "Completed", Action::Status("done".into())),
                Task::Dismiss { key } => (key, "Dismissed", Action::Status("dismissed".into())),
                Task::List { .. } | Task::History { .. } => unreachable!(),
            };
            let keys = tasks::matching_keys(&conn, &key)?;
            let [id] = keys.as_slice() else {
                if keys.is_empty() {
                    println!("No task starting with '{key}'.");
                } else {
                    println!("'{key}' matches {} tasks. Use more characters.", keys.len());
                }
                return Ok(ExitCode::FAILURE);
            };
            let now = chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Micros, true);
            match tasks::mutate(&mut conn, id, action, &now) {
                Ok(Some(_)) => println!("{verb} {}", id.chars().take(8).collect::<String>()),
                Ok(None) => return Ok(ExitCode::FAILURE),
                Err(TaskError::Invalid(message)) => return Err(message.into()),
                Err(TaskError::Database(err)) => return Err(err.into()),
            }
        }
    }
    Ok(ExitCode::SUCCESS)
}

fn list(conn: &Connection, limit: i64, all: bool) -> rusqlite::Result<()> {
    let mut rows = vec![["key", "intent", "status", "title"].map(String::from)];
    for row in tasks::list_for_cli(conn, limit, all)? {
        let text = |field: &str, count| {
            row[field]
                .as_str()
                .unwrap_or("")
                .chars()
                .take(count)
                .collect::<String>()
        };
        let mut title = text("title", 52);
        if row["title_locked"].as_i64() == Some(1) {
            title.push_str(" (edited)");
        }
        rows.push([
            text("task_key", 8),
            text("intent", usize::MAX),
            text("status", usize::MAX),
            title,
        ]);
    }
    if rows.len() == 1 {
        println!("No tasks. Run `cos sync`.");
    } else {
        table("tasks", &rows);
    }
    Ok(())
}

fn table<const N: usize>(title: &str, rows: &[[String; N]]) {
    let widths: [usize; N] =
        std::array::from_fn(|i| rows.iter().map(|row| row[i].width()).max().unwrap_or(0));
    let width = widths.iter().sum::<usize>() + N * 3 + 1;
    println!("{title:^width$}");
    let border = |left, middle: &str, right| {
        let line = widths.map(|width| "─".repeat(width + 2)).join(middle);
        println!("{left}{line}{right}");
    };
    border('┌', "┬", '┐');
    for (i, row) in rows.iter().enumerate() {
        if i == 1 {
            border('├', "┼", '┤');
        }
        print!("│");
        for (text, width) in row.iter().zip(widths) {
            print!(" {text}{} │", " ".repeat(width - text.width()));
        }
        println!();
    }
    border('└', "┴", '┘');
}
