// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

use cos_backend::{
    ingest::{
        self, Cluster, Extractor, Intent, Message, SourceCollection, SourceStatus, TaskProposal,
    },
    storage,
    tasks::{self, Action},
};
use rusqlite::Connection;
use serde_json::json;

const FIRST_SYNC: &str = "2026-12-17T09:00:00Z";
const SECOND_SYNC: &str = "2026-12-17T09:15:00Z";

struct DeterministicExtractor;

impl Extractor for DeterministicExtractor {
    fn extract(&self, cluster: &Cluster) -> Result<Vec<TaskProposal>, String> {
        let message = &cluster.messages[0];
        Ok(vec![TaskProposal {
            intent: Intent::Review,
            title: format!("Review {}", message.title),
            detail: "A colleague requested a review.".into(),
            rank_rationale: String::new(),
            priority: Some(82),
            project_key: Some("administrative".into()),
        }])
    }
}

fn database() -> Connection {
    let mut connection = Connection::open_in_memory().unwrap();
    storage::migrate(&mut connection).unwrap();
    connection
}

fn message(external_id: &str, conversation_id: &str) -> Message {
    Message {
        external_id: external_id.into(),
        kind: "message".into(),
        thread_key: Some(conversation_id.into()),
        title: "the project plan".into(),
        body: "Please review the project plan.".into(),
        author: "colleague@example.test".into(),
        url: format!("https://mail.example.test/messages/{external_id}"),
        created_at: Some(FIRST_SYNC.into()),
        updated_at: Some(FIRST_SYNC.into()),
        signals: json!({}),
        raw: json!({}),
    }
}

fn ready(messages: Vec<Message>) -> SourceCollection {
    SourceCollection::Ready {
        source: "outlook_mail".into(),
        messages,
    }
}

fn task_key() -> String {
    ingest::task_key("thread:outlook_mail:first-conversation", Intent::Review)
}

#[test]
fn stable_task_identity_is_a_closed_intent_and_thread_cluster_hash() {
    assert_eq!(
        ingest::task_key("thread:outlook_mail:first-conversation", Intent::Review),
        "69e79aa5a713955c7b33aadc269a2c9c"
    );
    assert_eq!(
        Intent::ALL,
        [
            Intent::Reply,
            Intent::Review,
            Intent::Decide,
            Intent::Attend,
            Intent::FollowUp,
            Intent::Do,
        ]
    );
}

#[test]
fn synthetic_outlook_message_creates_one_task_with_evidence() {
    let mut connection = database();
    let report = ingest::ingest(
        &mut connection,
        [ready(vec![message("first-message", "first-conversation")])],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();

    assert_eq!(report.outcomes.len(), 1);
    assert_eq!(report.outcomes[0].status, SourceStatus::Succeeded);
    assert_eq!(report.outcomes[0].created_tasks, 1);
    assert_eq!(
        connection
            .query_row("SELECT COUNT(*) FROM items", [], |row| row.get::<_, i64>(0))
            .unwrap(),
        1
    );
    assert_eq!(
        connection
            .query_row(
                "SELECT title FROM tasks WHERE task_key=?",
                [task_key()],
                |row| { row.get::<_, String>(0) }
            )
            .unwrap(),
        "Review the project plan"
    );
    assert_eq!(
        connection
            .query_row(
                "SELECT item_key FROM task_evidence WHERE task_key=?",
                [task_key()],
                |row| row.get::<_, String>(0),
            )
            .unwrap(),
        "outlook_mail:message:first-message"
    );
}

#[test]
fn resync_is_idempotent_and_preserves_user_status_and_locks() {
    let mut connection = database();
    let collection = ready(vec![message("first-message", "first-conversation")]);
    ingest::ingest(
        &mut connection,
        [collection.clone()],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();
    tasks::mutate(
        &mut connection,
        &task_key(),
        Action::Edit("title".into(), json!("My review wording")),
        SECOND_SYNC,
    )
    .unwrap();
    tasks::mutate(
        &mut connection,
        &task_key(),
        Action::Status("done".into()),
        SECOND_SYNC,
    )
    .unwrap();

    let report = ingest::ingest(
        &mut connection,
        [collection],
        &DeterministicExtractor,
        "second-sync",
        SECOND_SYNC,
    )
    .unwrap();

    assert_eq!(report.outcomes[0].created_tasks, 0);
    assert_eq!(report.outcomes[0].refreshed_tasks, 1);
    let row = connection
        .query_row(
            "SELECT title,title_locked,status,completed_at FROM tasks WHERE task_key=?",
            [task_key()],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, i64>(1)?,
                    row.get::<_, String>(2)?,
                    row.get::<_, Option<String>>(3)?,
                ))
            },
        )
        .unwrap();
    assert_eq!(row.0, "My review wording");
    assert_eq!(row.1, 1);
    assert_eq!(row.2, "done");
    assert_eq!(row.3.as_deref(), Some(SECOND_SYNC));
    assert_eq!(
        connection
            .query_row(
                "SELECT COUNT(*) FROM task_evidence WHERE task_key=?",
                [task_key()],
                |row| row.get::<_, i64>(0),
            )
            .unwrap(),
        1
    );
}

#[test]
fn second_independent_message_creates_a_second_task() {
    let mut connection = database();
    let first = message("first-message", "first-conversation");
    let second = message("second-message", "second-conversation");
    ingest::ingest(
        &mut connection,
        [ready(vec![first.clone()])],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();

    let report = ingest::ingest(
        &mut connection,
        [ready(vec![first, second])],
        &DeterministicExtractor,
        "second-sync",
        SECOND_SYNC,
    )
    .unwrap();

    assert_eq!(report.outcomes[0].created_tasks, 1);
    assert_eq!(
        connection
            .query_row("SELECT COUNT(*) FROM tasks", [], |row| row.get::<_, i64>(0))
            .unwrap(),
        2
    );
    assert_eq!(
        connection
            .query_row("SELECT COUNT(*) FROM task_evidence", [], |row| {
                row.get::<_, i64>(0)
            })
            .unwrap(),
        2
    );
}

#[test]
fn failed_source_does_not_prevent_a_healthy_source_from_ingesting() {
    let mut connection = database();
    let report = ingest::ingest(
        &mut connection,
        [
            SourceCollection::Failed {
                source: "broken-source".into(),
                error: "connector timeout".into(),
            },
            ready(vec![message("first-message", "first-conversation")]),
        ],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();

    assert_eq!(report.outcomes.len(), 2);
    assert_eq!(report.outcomes[0].status, SourceStatus::Failed);
    assert_eq!(
        report.outcomes[0].error.as_deref(),
        Some("connector timeout")
    );
    assert_eq!(report.outcomes[1].status, SourceStatus::Succeeded);
    assert_eq!(
        connection
            .query_row("SELECT COUNT(*) FROM tasks", [], |row| row.get::<_, i64>(0))
            .unwrap(),
        1
    );
}

#[test]
fn a_sighting_refreshes_signals_without_creating_a_false_item_revision() {
    let mut connection = database();
    let first = message("first-message", "first-conversation");
    ingest::ingest(
        &mut connection,
        [ready(vec![first.clone()])],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();
    let mut same_content = first;
    same_content.signals = json!({"awaiting_me": true, "chain_distance": 0});
    same_content.raw = json!({"observed": "second-sync"});

    ingest::ingest(
        &mut connection,
        [ready(vec![same_content])],
        &DeterministicExtractor,
        "second-sync",
        SECOND_SYNC,
    )
    .unwrap();

    let row = connection
        .query_row(
            "SELECT signals_json,raw_json,revision,last_seen_run FROM items WHERE item_key='outlook_mail:message:first-message'",
            [],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, i64>(2)?,
                    row.get::<_, String>(3)?,
                ))
            },
        )
        .unwrap();
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&row.0).unwrap()["awaiting_me"],
        true
    );
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&row.1).unwrap()["observed"],
        "second-sync"
    );
    assert_eq!(row.2, 1);
    assert_eq!(row.3, "second-sync");
}

#[test]
fn content_change_creates_one_item_revision_without_a_second_task() {
    let mut connection = database();
    let first = message("first-message", "first-conversation");
    ingest::ingest(
        &mut connection,
        [ready(vec![first.clone()])],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();
    let mut changed = first;
    let old_body = changed.body.clone();
    changed.body = "Please review the revised project plan.".into();
    changed.updated_at = Some(SECOND_SYNC.into());

    ingest::ingest(
        &mut connection,
        [ready(vec![changed])],
        &DeterministicExtractor,
        "second-sync",
        SECOND_SYNC,
    )
    .unwrap();

    let archived: (String, String) = connection
        .query_row(
            "SELECT body, superseded_by_run FROM item_revisions WHERE revision=1",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!(archived, (old_body, "second-sync".into()));

    assert_eq!(
        connection
            .query_row(
                "SELECT revision FROM items WHERE item_key='outlook_mail:message:first-message'",
                [],
                |row| row.get::<_, i64>(0)
            )
            .unwrap(),
        2
    );
    assert_eq!(
        connection
            .query_row("SELECT COUNT(*) FROM tasks", [], |row| row.get::<_, i64>(0))
            .unwrap(),
        1
    );
}

#[test]
fn a_cluster_alias_is_resolved_before_creating_task_identity() {
    let mut connection = database();
    connection
        .execute(
            "INSERT INTO cluster_alias(from_key,to_key,reason,at) VALUES (?,?,?,?)",
            [
                "thread:outlook_mail:first-conversation",
                "canonical-cluster",
                "test merge",
                FIRST_SYNC,
            ],
        )
        .unwrap();

    ingest::ingest(
        &mut connection,
        [ready(vec![message("first-message", "first-conversation")])],
        &DeterministicExtractor,
        "first-sync",
        FIRST_SYNC,
    )
    .unwrap();

    let key = ingest::task_key("canonical-cluster", Intent::Review);
    assert!(connection
        .query_row("SELECT 1 FROM tasks WHERE task_key=?", [key], |_| Ok(()))
        .is_ok());
    assert_eq!(
        connection
            .query_row(
                "SELECT cluster_key FROM items WHERE item_key='outlook_mail:message:first-message'",
                [],
                |row| row.get::<_, String>(0),
            )
            .unwrap(),
        "canonical-cluster"
    );
}

#[test]
fn automatic_assignment_only_updates_eligible_tasks() {
    let mut db = database();
    let batch = ready(vec![message("first-message", "first-conversation")]);
    ingest::ingest(
        &mut db,
        [batch.clone()],
        &DeterministicExtractor,
        "initial",
        FIRST_SYNC,
    )
    .unwrap();
    for condition in [
        "status='open'",
        "status='done', project_basis=''",
        "status='open', suppressed=1, project_basis=''",
    ] {
        db.execute(
            &format!("UPDATE tasks SET project_key=NULL, {condition}"),
            [],
        )
        .unwrap();
        ingest::ingest(
            &mut db,
            [batch.clone()],
            &DeterministicExtractor,
            "repeat",
            SECOND_SYNC,
        )
        .unwrap();
        let project: Option<String> = db
            .query_row("SELECT project_key FROM tasks", [], |r| r.get(0))
            .unwrap();
        assert_eq!(project, None, "{condition}");
    }
}
