# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

from datetime import UTC, datetime

import pytest

from chief_of_staff.briefing.collect import persist
from chief_of_staff.connectors.account_collection import AccountConnector
from chief_of_staff.connectors.base import FetchContext, FetchResult, Item
from chief_of_staff.storage.db import connect
from chief_of_staff.storage.items_repo import ItemsRepo
from chief_of_staff.storage.migrate import migrate
from chief_of_staff.time_utils import Window


@pytest.mark.parametrize(
    "source,kind", [("gmail", "message"), ("jira", "issue"), ("outlook_mail", "message")]
)
def test_two_accounts_keep_identical_remote_ids_separate_across_restart(tmp_path, source, kind):
    class Fixture:
        name = source
        credential = source

        def fetch(self, ctx):
            assert not ctx.chain and not ctx.chain_ids
            last = ctx.read_imap_cursor("inbox")
            remote_id = f"TEST-{last + 1}"
            return FetchResult(
                self.name,
                [
                    Item(
                        self.name, kind, remote_id, "Re: TEST-1", author=ctx.me, thread_key="thread"
                    )
                ],
                imap_cursor=("inbox", last + 1),
            )

    path = tmp_path / "accounts.db"
    now = datetime.now(UTC)
    for run in (1, 2):
        db = connect(path)
        migrate(db)
        repo = ItemsRepo(db)
        ctx = FetchContext(
            Window(now, now, 1, "manual"),
            "global",
            chain={"other": 1},
            read_imap_cursor=repo.imap_cursor,
        )
        results = [
            AccountConnector(Fixture(), "configured", account, account + "@example.org").fetch(ctx)
            for account in ("one", "two")
        ]
        persist(
            [item for res in results for item in res.items],
            repo,
            run_id="test",
            additional_cursors=tuple(res.imap_cursor for res in results),
        )
        rows = db.execute("SELECT author,cluster_key,external_id FROM items").fetchall()
        assert len(rows) == run * 2
        first = {row["cluster_key"] for row in rows if row["author"] == "one@example.org"}
        second = {row["cluster_key"] for row in rows if row["author"] == "two@example.org"}
        assert first.isdisjoint(second)
        assert {row["author"] for row in rows} == {"one@example.org", "two@example.org"}
        assert {res.items[0].raw["cos_external_id"] for res in results} == {f"TEST-{run}"}
        db.close()
