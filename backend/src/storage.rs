// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use chrono::{SecondsFormat, Utc};
use rusqlite::{Connection, Result, TransactionBehavior};
use std::path::Path;

const MIGRATIONS: &[(i64, &str, &str)] = include!(concat!(env!("OUT_DIR"), "/migrations.rs"));

pub fn open(path: &Path) -> Result<Connection> {
    let db = Connection::open(path)?;
    db.execute_batch(
        "PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL;
                      PRAGMA foreign_keys=ON; PRAGMA synchronous=NORMAL;",
    )?;
    Ok(db)
}

pub fn migrate(db: &mut Connection) -> Result<Vec<(i64, &'static str)>> {
    apply(db, MIGRATIONS)
}

fn ensure_table(db: &Connection) -> Result<()> {
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)",
    )
}

pub fn status(db: &Connection) -> Result<Vec<(i64, &'static str, bool)>> {
    ensure_table(db)?;
    let mut applied = db.prepare("SELECT 1 FROM schema_migrations WHERE version=?1")?;
    MIGRATIONS
        .iter()
        .map(|&(version, name, _)| Ok((version, name, applied.exists([version])?)))
        .collect()
}

fn apply(
    db: &mut Connection,
    migrations: &'static [(i64, &str, &str)],
) -> Result<Vec<(i64, &'static str)>> {
    ensure_table(db)?;
    let mut applied = Vec::new();
    for &(version, name, sql) in migrations {
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if !tx
            .prepare("SELECT 1 FROM schema_migrations WHERE version=?1")?
            .exists([version])?
        {
            // rusqlite uses SQLite's parser for trigger bodies and preserves the outer transaction.
            tx.execute_batch(sql)?;
            let stamp = Utc::now().to_rfc3339_opts(SecondsFormat::Micros, true);
            tx.execute(
                "INSERT INTO schema_migrations(version,name,applied_at) VALUES (?,?,?)",
                (version, name, stamp),
            )?;
            applied.push((version, name));
        }
        tx.commit()?;
    }
    Ok(applied)
}

pub(crate) fn object(row: &rusqlite::Row<'_>) -> rusqlite::Result<serde_json::Value> {
    use rusqlite::types::ValueRef;
    use serde_json::{json, Map, Value};
    let mut values = Map::new();
    for (index, name) in row.as_ref().column_names().iter().enumerate() {
        let value = match row.get_ref(index)? {
            ValueRef::Null => Value::Null,
            ValueRef::Integer(value) => json!(value),
            ValueRef::Real(value) => json!(value),
            ValueRef::Text(value) => json!(String::from_utf8_lossy(value)),
            ValueRef::Blob(_) => {
                return Err(rusqlite::Error::InvalidColumnType(
                    index,
                    (*name).into(),
                    rusqlite::types::Type::Blob,
                ))
            }
        };
        values.insert((*name).into(), value);
    }
    Ok(Value::Object(values))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failed_migration_rolls_back_data_schema_and_version() {
        let mut db = Connection::open_in_memory().unwrap();
        migrate(&mut db).unwrap();
        db.execute_batch("CREATE TABLE saved(title TEXT); INSERT INTO saved VALUES ('original');")
            .unwrap();
        let failed = apply(
            &mut db,
            &[(
                999,
                "fail",
                "UPDATE saved SET title='changed';
            CREATE TABLE partial(id INTEGER); INSERT INTO missing VALUES(1);",
            )],
        );
        assert!(failed.is_err());
        assert_eq!(
            db.query_row("SELECT title FROM saved", [], |row| row.get::<_, String>(0))
                .unwrap(),
            "original"
        );
        assert!(!db
            .prepare("SELECT 1 FROM sqlite_schema WHERE name='partial'")
            .unwrap()
            .exists([])
            .unwrap());
        assert!(!db
            .prepare("SELECT 1 FROM schema_migrations WHERE version=999")
            .unwrap()
            .exists([])
            .unwrap());
        assert!(migrate(&mut db).unwrap().is_empty());
    }
}
