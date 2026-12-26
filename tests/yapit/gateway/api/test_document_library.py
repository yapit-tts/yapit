"""What a reader does with documents they have: list, rename, share, export, copy and delete them, up to the storage
their account comes with.
"""

import datetime as dt
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlmodel import select

from yapit.gateway.api.v1 import documents
from yapit.gateway.auth import User, authenticate
from yapit.gateway.db import get_engine
from yapit.gateway.domain_models import Document, Plan, PlanTier, SubscriptionStatus, UserSubscription

NOW = dt.datetime.now(dt.UTC)


async def create(client, content: str = "Some text.", title: str | None = "Notes") -> str:
    response = await client.post("/v1/documents/text", json={"content": content, "title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def titles(client, **query) -> list[str]:
    return [doc["title"] for doc in (await client.get("/v1/documents", params=query)).json()]


async def test_the_library_lists_the_last_played_document_first(client, as_test_user):
    first, _, _ = [await create(client, title=title) for title in ("First", "Second", "Third")]
    assert await titles(client) == ["Third", "Second", "First"]

    await client.patch(f"/v1/documents/{first}/position", json={"block_idx": 0, "playing": True})

    assert await titles(client) == ["First", "Third", "Second"]
    assert await titles(client, offset=1, limit=1) == ["Third"]


async def test_the_library_lists_documents_without_reading_their_text(client, as_test_user, session):
    book = Document(
        user_id=as_test_user.id,
        title="War and Peace",
        original_text="Well, Prince",
        structured_content="{}",
        is_public=True,
        created=dt.datetime(2026, 12, 26, 9, 30, tzinfo=dt.UTC),
    )
    session.add(book)
    await session.commit()
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        listed = await client.get("/v1/documents")
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert listed.json() == [
        {"id": str(book.id), "title": "War and Peace", "created": "2026-12-26T09:30:00+00:00", "is_public": True}
    ]
    assert statements, "the list should have come from the database"
    assert not [s for s in statements if "original_text" in s or "structured_content" in s]


async def test_renaming_a_document_leaves_it_shared_and_unsharing_leaves_its_title(client, as_test_user):
    doc = await create(client)
    await client.patch(f"/v1/documents/{doc}", json={"is_public": True})

    renamed = await client.patch(f"/v1/documents/{doc}", json={"title": "Field notes"})
    assert renamed.json() == {"id": doc, "title": "Field notes", "is_public": True}

    unshared = await client.patch(f"/v1/documents/{doc}", json={"is_public": False})
    assert unshared.json() == {"id": doc, "title": "Field notes", "is_public": False}


async def test_deleting_old_documents_keeps_newer_ones_and_other_readers(client, session, as_test_user):
    def document(title: str, days_old: int, user_id: str = as_test_user.id) -> Document:
        created = NOW - dt.timedelta(days=days_old)
        return Document(user_id=user_id, title=title, original_text="", structured_content="", created=created)

    session.add_all([document("Old", 31), document("New", 29), document("Theirs", 31, "someone-else")])
    await session.commit()

    response = await client.delete("/v1/documents/bulk", params={"older_than_days": 30})
    assert response.json() == {"deleted_count": 1}
    assert await titles(client) == ["New"]

    response = await client.delete("/v1/documents/bulk")
    assert response.json() == {"deleted_count": 1}
    assert (await session.exec(select(Document.title))).all() == ["Theirs"]


async def test_a_deleted_document_is_gone(client, as_test_user):
    doc = await create(client)

    assert (await client.delete(f"/v1/documents/{doc}")).status_code == 204

    for path in ("", "/blocks", "/md", "/og-preview"):
        assert (await client.get(f"/v1/documents/{doc}{path}")).status_code == 404


async def test_a_document_stored_in_an_unreadable_format_asks_for_a_new_upload(client, session, as_test_user):
    doc = Document(user_id=as_test_user.id, title="Old", original_text="", structured_content='{"version": "0"}')
    session.add(doc)
    await session.commit()

    response = await client.get(f"/v1/documents/{doc.id}/blocks")

    assert response.status_code == 422
    assert "re-upload" in response.json()["detail"]


ANNOTATED = (
    "Let <yap-show>$x$</yap-show> <yap-speak>x</yap-speak> be.\n\n![](a.png)<yap-cap>A cat</yap-cap>\n\n"
    "End<yap-speak>of it</yap-speak>."
)


async def test_a_documents_markdown_comes_with_and_without_what_is_only_spoken(client, as_test_user):
    doc = await create(client, ANNOTATED, title='Über "x"')

    plain = await client.get(f"/v1/documents/{doc}/md")
    annotated = await client.get(f"/v1/documents/{doc}/md-annotated")

    assert plain.text == "Let $x$ be.\n\n![](a.png)A cat\n\nEnd."
    assert annotated.text == ANNOTATED
    assert plain.headers["content-disposition"] == "inline; filename=\"?ber 'x'.md\""
    assert annotated.headers["content-disposition"] == "inline; filename=\"?ber 'x' (annotated).md\""


async def test_a_link_preview_shows_only_shared_documents_and_escapes_their_title(client, as_test_user):
    doc = await create(client, title="<script>alert(1)</script>")
    assert (await client.get(f"/v1/documents/{doc}/og-preview")).status_code == 404

    await client.patch(f"/v1/documents/{doc}", json={"is_public": True})
    preview = await client.get(f"/v1/documents/{doc}/og-preview")

    assert '<meta property="og:title" content="&lt;script&gt;alert(1)&lt;/script&gt;" />' in preview.text
    assert f"https://yapit.md/listen/{doc}" in preview.text
    assert "no-store" in preview.headers["cache-control"]


async def test_a_shared_document_is_copied_into_the_readers_library_as_their_own(client, app, as_test_user):
    doc = await create(client, "Shared text.")
    reader = User(id="reader", is_anonymous=False)
    app.dependency_overrides[authenticate] = lambda: reader
    assert (await client.post(f"/v1/documents/{doc}/import")).status_code == 404

    app.dependency_overrides[authenticate] = lambda: as_test_user
    await client.patch(f"/v1/documents/{doc}", json={"is_public": True})
    app.dependency_overrides[authenticate] = lambda: reader
    imported = await client.post(f"/v1/documents/{doc}/import")

    assert imported.status_code == 201
    copy = imported.json()["id"]
    assert copy != doc
    assert await titles(client) == ["Notes"]
    renamed = await client.patch(f"/v1/documents/{copy}", json={"title": "Mine"})
    assert renamed.json()["is_public"] is False
    assert (await client.patch(f"/v1/documents/{doc}", json={"title": "Mine"})).status_code == 403


@pytest.mark.parametrize(
    ("user", "ever_paid", "limit", "shown"),
    [
        (User(id="guest", is_anonymous=True), None, 100, "100B"),
        (User(id="free", is_anonymous=False), None, 2048, "2.0KB"),
        (User(id="trial", is_anonymous=False), False, 2048, "2.0KB"),
        (User(id="paid", is_anonymous=False), True, 3 * 1024 * 1024, "3.0MB"),
    ],
    ids=["guest", "free", "trial", "paid"],
)
async def test_a_full_account_takes_no_more_documents(client, app, session, monkeypatch, user, ever_paid, limit, shown):
    monkeypatch.setattr(documents, "MAX_STORAGE_GUEST", 100)
    monkeypatch.setattr(documents, "MAX_STORAGE_FREE", 2048)
    monkeypatch.setattr(documents, "MAX_STORAGE_PAID", 3 * 1024 * 1024)
    app.dependency_overrides[authenticate] = lambda: user
    if ever_paid is not None:
        plan = Plan(tier=PlanTier.basic, name="Basic")
        session.add(plan)
        await session.flush()
        period = {"current_period_start": NOW, "current_period_end": NOW + dt.timedelta(days=30)}
        session.add(
            UserSubscription(
                user_id=user.id, plan_id=plan.id, status=SubscriptionStatus.active, ever_paid=ever_paid, **period
            )
        )
    session.add(Document(user_id=user.id, title="Big", original_text="x" * (limit - 1), structured_content=""))
    await session.commit()

    await create(client, "fits")
    refused = await client.post("/v1/documents/text", json={"content": "one more"})

    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "STORAGE_LIMIT_EXCEEDED"
    assert f"/ {shown})" in refused.json()["detail"]["message"]


async def test_an_unknown_document_is_not_found(client, as_test_user):
    assert (await client.get(f"/v1/documents/{uuid4()}")).status_code == 404
