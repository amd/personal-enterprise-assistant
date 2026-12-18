// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

//! Deterministic ingestion of collected source messages.
//!
//! Connectors and model clients remain outside this module. They supply a
//! structured collection and an extractor, which makes the persistence path
//! testable with synthetic inputs and prevents one failed source from stopping
//! a healthy source.

use chrono::{DateTime, SecondsFormat};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, error::Error, fmt};

fn empty_object() -> Value {
    Value::Object(Default::default())
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Intent {
    Reply,
    Review,
    Decide,
    Attend,
    FollowUp,
    Do,
}

impl Intent {
    pub const ALL: [Self; 6] = [
        Self::Reply,
        Self::Review,
        Self::Decide,
        Self::Attend,
        Self::FollowUp,
        Self::Do,
    ];

    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Reply => "reply",
            Self::Review => "review",
            Self::Decide => "decide",
            Self::Attend => "attend",
            Self::FollowUp => "follow_up",
            Self::Do => "do",
        }
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct Message {
    pub external_id: String,
    pub kind: String,
    pub thread_key: Option<String>,
    pub title: String,
    pub body: String,
    pub author: String,
    pub url: String,
    pub created_at: Option<String>,
    pub updated_at: Option<String>,
    #[serde(default = "empty_object")]
    pub signals: Value,
    #[serde(default = "empty_object")]
    pub raw: Value,
}

#[derive(Clone, Debug, PartialEq)]
pub enum SourceCollection {
    Ready {
        source: String,
        messages: Vec<Message>,
    },
    Failed {
        source: String,
        error: String,
    },
}

#[derive(Clone, Debug, PartialEq)]
pub struct Cluster {
    pub source: String,
    pub key: String,
    pub messages: Vec<Message>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq)]
pub struct TaskProposal {
    pub intent: Intent,
    pub title: String,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub rank_rationale: String,
    #[serde(default)]
    pub priority: Option<i64>,
    #[serde(default)]
    pub project_key: Option<String>,
}

pub trait Extractor {
    /// Return zero or more candidates for one stable cluster.
    ///
    /// The extractor supplies task content. It cannot supply cluster identity
    /// or intent text outside the closed [`Intent`] vocabulary.
    fn extract(&self, cluster: &Cluster) -> Result<Vec<TaskProposal>, String>;
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SourceStatus {
    Succeeded,
    Failed,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SourceOutcome {
    pub source: String,
    pub status: SourceStatus,
    pub items_seen: usize,
    pub created_tasks: usize,
    pub refreshed_tasks: usize,
    pub error: Option<String>,
}

#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct RunReport {
    pub outcomes: Vec<SourceOutcome>,
}

#[derive(Debug)]
pub enum IngestError {
    Database(rusqlite::Error),
}

impl From<rusqlite::Error> for IngestError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Database(error)
    }
}

impl fmt::Display for IngestError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Database(error) => write!(formatter, "database error: {error}"),
        }
    }
}

impl Error for IngestError {}

/// Build the permanent identity for one task.
///
/// The title and any other model output are deliberately excluded. A changed
/// model phrasing must refresh the existing task rather than create another.
pub fn task_key(cluster_key: &str, intent: Intent) -> String {
    digest(&format!("{cluster_key}\0{}", intent.as_str()))[..32].into()
}

/// Build an order-independent fingerprint for the items that support a task.
pub fn evidence_hash(item_keys: &[String]) -> String {
    let mut keys = item_keys.to_vec();
    keys.sort();
    keys.dedup();
    digest(&keys.join("\0"))[..16].into()
}

/// Persist ready collections and return failures as data so later sources run.
pub fn ingest(
    connection: &mut Connection,
    collections: impl IntoIterator<Item = SourceCollection>,
    extractor: &impl Extractor,
    run_id: &str,
    now: &str,
) -> Result<RunReport, IngestError> {
    let mut report = RunReport::default();
    for collection in collections {
        match collection {
            SourceCollection::Failed { source, error } => {
                report.outcomes.push(SourceOutcome {
                    source,
                    status: SourceStatus::Failed,
                    items_seen: 0,
                    created_tasks: 0,
                    refreshed_tasks: 0,
                    error: Some(error),
                });
            }
            SourceCollection::Ready { source, messages } => {
                let plans = match plan(&source, messages, extractor) {
                    Ok(plans) => plans,
                    Err(error) => {
                        report.outcomes.push(SourceOutcome {
                            source,
                            status: SourceStatus::Failed,
                            items_seen: 0,
                            created_tasks: 0,
                            refreshed_tasks: 0,
                            error: Some(error),
                        });
                        continue;
                    }
                };
                let item_count = plans.iter().map(|plan| plan.cluster.messages.len()).sum();
                let (created_tasks, refreshed_tasks) = persist(connection, &plans, run_id, now)?;
                report.outcomes.push(SourceOutcome {
                    source,
                    status: SourceStatus::Succeeded,
                    items_seen: item_count,
                    created_tasks,
                    refreshed_tasks,
                    error: None,
                });
            }
        }
    }
    Ok(report)
}

#[derive(Clone, Debug)]
struct Plan {
    cluster: Cluster,
    proposals: Vec<TaskProposal>,
}

fn plan(
    source: &str,
    messages: Vec<Message>,
    extractor: &impl Extractor,
) -> Result<Vec<Plan>, String> {
    if source.trim().is_empty() {
        return Err("source must not be empty".into());
    }
    let mut groups = BTreeMap::<String, Vec<Message>>::new();
    for message in messages {
        if message.external_id.trim().is_empty()
            || message.kind.trim().is_empty()
            || !message.signals.is_object()
            || !message.raw.is_object()
        {
            return Err("message external_id and kind must not be empty".into());
        }
        groups
            .entry(cluster_key(source, &message))
            .or_default()
            .push(message);
    }
    let mut plans = Vec::with_capacity(groups.len());
    for (key, messages) in groups {
        let cluster = Cluster {
            source: source.into(),
            key,
            messages,
        };
        let proposals = extractor.extract(&cluster)?;
        plans.push(Plan { cluster, proposals });
    }
    Ok(plans)
}

fn cluster_key(source: &str, message: &Message) -> String {
    match message
        .thread_key
        .as_deref()
        .map(str::trim)
        .filter(|key| !key.is_empty())
    {
        Some(thread_key) => format!("thread:{source}:{thread_key}"),
        None => item_key(source, message),
    }
}

// A fresh extraction has no age or due-date adjustment. A follow-up ranking
// pass can supply an explicit score, including those adjustments.
fn fresh_priority(intent: Intent, messages: &[Message]) -> i64 {
    let present = |key: &str| messages.iter().any(|item| item.signals[key] == true);
    let nearest = messages
        .iter()
        .filter_map(|item| item.signals["chain_distance"].as_i64())
        .min();
    let intent_weight = match intent {
        Intent::Decide => 14,
        Intent::Review => 12,
        Intent::Reply => 10,
        Intent::Do => 8,
        Intent::FollowUp => 2,
        Intent::Attend => -12,
    };
    let chain_weight = match nearest {
        Some(1) => 20,
        Some(2) => 8,
        _ => 0,
    };
    (40 + intent_weight
        + chain_weight
        + 30 * i64::from(present("awaiting_me"))
        + 15 * i64::from(present("has_deadline")))
    .clamp(1, 99)
}

fn persist(
    connection: &mut Connection,
    plans: &[Plan],
    run_id: &str,
    now: &str,
) -> Result<(usize, usize), IngestError> {
    let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
    for plan in plans {
        let cluster = resolve_alias(&transaction, &plan.cluster.key)?;
        for message in &plan.cluster.messages {
            upsert_item(
                &transaction,
                &plan.cluster.source,
                &cluster,
                message,
                run_id,
                now,
            )?;
        }
    }

    let project_digest = projects_digest(&transaction)?;
    let mut created = 0;
    let mut refreshed = 0;
    for plan in plans {
        let cluster = resolve_alias(&transaction, &plan.cluster.key)?;
        let item_keys: Vec<_> = plan
            .cluster
            .messages
            .iter()
            .map(|message| item_key(&plan.cluster.source, message))
            .collect();
        let fingerprint = evidence_hash(&item_keys);
        for proposal in &plan.proposals {
            let priority = proposal
                .priority
                .unwrap_or_else(|| fresh_priority(proposal.intent, &plan.cluster.messages));
            let key = task_key(&cluster, proposal.intent);
            let existing: Option<(String, i64)> = transaction
                .query_row(
                    "SELECT title,title_locked FROM tasks WHERE task_key=?",
                    [&key],
                    |row| Ok((row.get(0)?, row.get(1)?)),
                )
                .optional()?;
            match existing {
                None => {
                    transaction.execute(
                        "INSERT INTO tasks (task_key,cluster_key,intent,title,detail,priority,rank_rationale,agent_priority,evidence_hash,created_run,created_at,last_agent_run,last_refreshed_at,last_evidence_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        params![key, cluster, proposal.intent.as_str(), proposal.title, proposal.detail, priority, proposal.rank_rationale, priority, fingerprint, run_id, now, run_id, now, now],
                    )?;
                    transaction.execute(
                        "INSERT INTO task_history(task_key,at,actor,field,old_value,new_value,run_id) VALUES (?,?,'agent','created',NULL,?,?)",
                        params![key, now, proposal.title, run_id],
                    )?;
                    created += 1;
                }
                Some((old_title, title_locked)) => {
                    transaction.execute(
                        "UPDATE tasks SET title=CASE WHEN title_locked=1 THEN title ELSE ? END, detail=CASE WHEN detail_locked=1 THEN detail ELSE ? END, priority=CASE WHEN priority_locked=1 THEN priority ELSE ? END, rank_rationale=?, agent_priority=?, evidence_hash=?, last_agent_run=?, last_refreshed_at=?, last_evidence_at=?, source_deleted=0, revision=revision+1 WHERE task_key=?",
                        params![proposal.title, proposal.detail, priority, proposal.rank_rationale, priority, fingerprint, run_id, now, now, key],
                    )?;
                    if title_locked == 0 && old_title != proposal.title {
                        transaction.execute(
                            "INSERT INTO task_history(task_key,at,actor,field,old_value,new_value,run_id) VALUES (?,?,'agent','title',?,?,?)",
                            params![key, now, old_title, proposal.title, run_id],
                        )?;
                    }
                    refreshed += 1;
                }
            }
            assign_project(
                &transaction,
                &key,
                proposal.project_key.as_deref(),
                &digest(&format!("{fingerprint}\0{project_digest}"))[..16],
                run_id,
                now,
            )?;
            for item_key in &item_keys {
                transaction.execute(
                    "INSERT INTO task_evidence(task_key,item_key,first_run,last_run) VALUES (?,?,?,?) ON CONFLICT(task_key,item_key) DO UPDATE SET last_run=excluded.last_run",
                    params![key, item_key, run_id, run_id],
                )?;
            }
        }
    }
    transaction.commit()?;
    Ok((created, refreshed))
}

fn upsert_item(
    transaction: &rusqlite::Transaction<'_>,
    source: &str,
    cluster: &str,
    message: &Message,
    run_id: &str,
    now: &str,
) -> Result<(), IngestError> {
    let key = item_key(source, message);
    let content = content_hash(message);
    let signals = message.signals.to_string();
    let raw = message.raw.to_string();
    if transaction.execute(
        "UPDATE items SET last_seen_run=?, last_seen_at=?, signals_json=?, raw_json=?, calendar_deleted=0
         WHERE item_key=? AND content_hash=?",
        params![run_id, now, signals, raw, key, content],
    )? > 0 {
        return Ok(());
    }
    transaction.execute(
        "INSERT INTO item_revisions (
             item_key, revision, title, body, content_hash, signals_json, source_updated_at,
             observed_at, superseded_at, superseded_by_run, body_delta_chars)
         SELECT item_key, revision, title, body, content_hash, signals_json, updated_at,
                last_seen_at, ?, ?, ? - length(coalesce(body, ''))
           FROM items WHERE item_key=?
         ON CONFLICT(item_key, revision) DO NOTHING",
        params![now, run_id, message.body.chars().count() as i64, key],
    )?;
    transaction.execute(
        "INSERT INTO items (
            item_key,source,kind,external_id,cluster_key,thread_key,url,title,body,author,
            created_at,updated_at,content_hash,signals_json,raw_json,first_seen_run,last_seen_run,
            last_seen_at,revision,calendar_deleted)
         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0)
         ON CONFLICT(item_key) DO UPDATE SET
            thread_key=excluded.thread_key, url=excluded.url, title=excluded.title,
            body=excluded.body, author=excluded.author, created_at=excluded.created_at,
            updated_at=excluded.updated_at, content_hash=excluded.content_hash,
            signals_json=excluded.signals_json, raw_json=excluded.raw_json,
            last_seen_run=excluded.last_seen_run, last_seen_at=excluded.last_seen_at,
            revision=items.revision+1, calendar_deleted=0",
        params![
            key,
            source,
            message.kind,
            message.external_id,
            cluster,
            message.thread_key,
            message.url,
            message.title,
            message.body,
            message.author,
            message.created_at,
            message.updated_at,
            content,
            signals,
            raw,
            run_id,
            run_id,
            now
        ],
    )?;
    Ok(())
}

fn item_key(source: &str, message: &Message) -> String {
    format!("{source}:{}:{}", message.kind, message.external_id)
}

fn resolve_alias(
    transaction: &rusqlite::Transaction<'_>,
    initial: &str,
) -> Result<String, IngestError> {
    let mut current = initial.to_owned();
    let mut seen = vec![current.clone()];
    for _ in 0..10 {
        let next: Option<String> = transaction
            .query_row(
                "SELECT to_key FROM cluster_alias WHERE from_key=?",
                [&current],
                |row| row.get(0),
            )
            .optional()?;
        let Some(next) = next else {
            break;
        };
        if seen.iter().any(|seen_key| seen_key == &next) {
            break;
        }
        current = next;
        seen.push(current.clone());
    }
    Ok(current)
}

fn content_hash(message: &Message) -> String {
    digest(&format!(
        "{}\0{}\0{}",
        message.title,
        message.body,
        canonical_model_stamp(message.updated_at.as_deref())
    ))
}

fn canonical_model_stamp(value: Option<&str>) -> String {
    value
        .map(|stamp| {
            DateTime::parse_from_rfc3339(stamp)
                .map(|date| {
                    let format = if date.timestamp_subsec_micros() == 0 {
                        SecondsFormat::Secs
                    } else {
                        SecondsFormat::Micros
                    };
                    date.to_rfc3339_opts(format, false)
                })
                .unwrap_or_else(|_| stamp.to_owned())
        })
        .unwrap_or_default()
}

fn assign_project(
    transaction: &rusqlite::Transaction<'_>,
    task_key: &str,
    project_key: Option<&str>,
    basis: &str,
    run_id: &str,
    now: &str,
) -> Result<(), IngestError> {
    let previous: Option<String> = transaction.query_row(
        "SELECT project_key FROM tasks WHERE task_key=?",
        [task_key],
        |row| row.get(0),
    )?;
    let changed = transaction.execute(
        "UPDATE tasks SET project_key=?1, project_basis=?2
         WHERE task_key=?3 AND project_locked=0 AND suppressed=0
           AND status IN ('open','likely_done') AND project_basis<>?2
           AND (?1 IS NULL OR EXISTS (SELECT 1 FROM projects WHERE project_key=?1))",
        params![project_key, basis, task_key],
    )?;
    if changed > 0 && previous.as_deref() != project_key {
        transaction.execute(
            "INSERT INTO task_history(task_key,at,actor,field,old_value,new_value,run_id) VALUES (?,?,'agent','project_key',?,?,?)",
            params![task_key, now, previous, project_key, run_id],
        )?;
    }
    Ok(())
}

fn projects_digest(transaction: &rusqlite::Transaction<'_>) -> Result<String, IngestError> {
    let mut statement = transaction.prepare(
        "SELECT project_key,name,instructions FROM projects ORDER BY is_default,position,lower(name),project_key",
    )?;
    let projects = statement
        .query_map([], |row| {
            Ok(format!(
                "{}\x1f{}\x1f{}",
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?
            ))
        })?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(digest(&projects.join("\x1e"))[..16].to_owned())
}

fn digest(value: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(value.as_bytes());
    format!("{:x}", hasher.finalize())
}
