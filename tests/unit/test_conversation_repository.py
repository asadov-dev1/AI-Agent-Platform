import pytest
from sqlalchemy import event

from app.repositories.conversation_repository import ConversationRepository
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio


async def _user(db_session, username: str):
    user = await UserRepository(db_session).create(username, "hash")
    await db_session.commit()
    return user


async def _seed(db_session, user_id: int, count: int) -> list[int]:
    """Creates `count` conversations; returns their ids oldest -> newest."""
    repo = ConversationRepository(db_session)
    ids = [(await repo.create(user_id, title=f"c{i}")).id for i in range(count)]
    await db_session.commit()
    return ids


async def test_page_is_newest_first_and_capped_at_limit(db_session):
    user = await _user(db_session, "page_user")
    ids = await _seed(db_session, user.id, 7)

    page = await ConversationRepository(db_session).list_page_for_user(
        user.id, before_id=None, limit=3
    )

    assert [c.id for c in page] == list(reversed(ids))[:3]


async def test_walking_the_cursor_returns_every_conversation_exactly_once(db_session):
    user = await _user(db_session, "walk_user")
    ids = await _seed(db_session, user.id, 7)
    repo = ConversationRepository(db_session)

    seen: list[int] = []
    before_id = None
    pages = 0
    while True:
        page = await repo.list_page_for_user(user.id, before_id=before_id, limit=3)
        if not page:
            break
        assert len(page) <= 3
        seen.extend(c.id for c in page)
        before_id = page[-1].id
        pages += 1

    assert seen == list(reversed(ids))  # complete, newest first, no duplicates, no gaps
    assert pages == 3  # 3 + 3 + 1


async def test_before_id_is_exclusive(db_session):
    user = await _user(db_session, "excl_user")
    ids = await _seed(db_session, user.id, 3)

    page = await ConversationRepository(db_session).list_page_for_user(
        user.id, before_id=ids[2], limit=10
    )

    assert [c.id for c in page] == [ids[1], ids[0]]


async def test_a_user_only_ever_sees_their_own_conversations_across_pages(db_session):
    alice = await _user(db_session, "iso_alice")
    bob = await _user(db_session, "iso_bob")
    # Interleave creation so ids of the two users alternate.
    repo = ConversationRepository(db_session)
    alice_ids, bob_ids = [], []
    for i in range(4):
        alice_ids.append((await repo.create(alice.id, title=f"a{i}")).id)
        bob_ids.append((await repo.create(bob.id, title=f"b{i}")).id)
    await db_session.commit()

    collected: list[int] = []
    before_id = None
    while page := await repo.list_page_for_user(alice.id, before_id=before_id, limit=2):
        collected.extend(c.id for c in page)
        before_id = page[-1].id

    assert collected == list(reversed(alice_ids))
    assert not set(collected) & set(bob_ids)


async def test_limit_is_enforced_in_sql_not_by_slicing_in_python(db_session):
    """The statement the repository sends must itself carry LIMIT, so the
    database never materializes the full history."""
    user = await _user(db_session, "sql_limit_user")
    await _seed(db_session, user.id, 3)
    captured: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured.append(statement)

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        await ConversationRepository(db_session).list_page_for_user(
            user.id, before_id=None, limit=2
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    selects = [s for s in captured if "FROM conversations" in s]
    assert len(selects) == 1
    assert "LIMIT" in selects[0].upper()
    assert "OFFSET" not in selects[0].upper()


async def test_listing_query_uses_the_composite_index_without_a_sort(db_session):
    """Runs EXPLAIN on the exact SQL the repository emits. Proves the
    migration's (user_id, id) index is present and serves the query as a
    bounded index scan -- not a scan of all the user's rows plus a sort.
    seqscan is disabled only so the planner's choice on a tiny test table
    cannot mask a missing index."""
    user = await _user(db_session, "plan_user")
    await _seed(db_session, user.id, 5)
    captured: list[tuple[str, tuple]] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        if "FROM conversations" in statement:
            captured.append((statement, parameters))

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        await ConversationRepository(db_session).list_page_for_user(
            user.id, before_id=10_000, limit=10
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    statement, parameters = captured[0]
    # db_session is bound to a connection (not an engine), so run the
    # EXPLAIN on that same connection. SET LOCAL keeps the planner hint
    # inside the test's transaction and off every other test.
    conn = await db_session.connection()
    await conn.exec_driver_sql("SET LOCAL enable_seqscan = off")
    rows = await conn.exec_driver_sql("EXPLAIN " + statement, parameters)
    plan = "\n".join(row[0] for row in rows)

    assert "ix_conversations_user_id_id" in plan, plan
    assert "Sort" not in plan, plan


async def test_org_project_conversations_resolve_their_own_organization(db_session):
    """Regression: the conversation's organization subquery sits inside the
    org-membership EXISTS, where auto-correlation added ``conversations`` to
    its FROM. With two org-project conversations in the database every
    lookup or listing of one failed ("more than one row returned by a
    subquery"). Each conversation must be checked against its OWN org."""
    from app.domain.organizations.models import Organization, OrganizationMember
    from app.domain.workspaces.models import Project, Workspace

    repo = ConversationRepository(db_session)
    owners, conversations = [], []
    for name in ("org_conv_a", "org_conv_b"):
        user = await _user(db_session, name)
        org = Organization(name=name, slug=name.replace("_", "-"), owner_id=user.id)
        db_session.add(org)
        await db_session.flush()
        db_session.add(OrganizationMember(organization_id=org.id, user_id=user.id, role="owner"))
        workspace = Workspace(owner_id=user.id, organization_id=org.id, name="w")
        db_session.add(workspace)
        await db_session.flush()
        project = Project(workspace_id=workspace.id, owner_id=user.id, name="p")
        db_session.add(project)
        await db_session.flush()
        conversations.append((await repo.create(user.id, title="c", project_id=project.id)).id)
        owners.append((user.id, org.id))
    await db_session.commit()

    for (user_id, _), conversation_id in zip(owners, conversations):
        assert (await repo.get_owned(conversation_id, user_id)).id == conversation_id
        assert [c.id for c in await repo.list_page_for_user(user_id, before_id=None, limit=10)] == [conversation_id]

    # Losing membership of its own organization hides it (and only it).
    (user_a, org_a), _ = owners
    from sqlalchemy import delete

    await db_session.execute(delete(OrganizationMember).where(OrganizationMember.organization_id == org_a))
    await db_session.commit()
    assert await repo.get_owned(conversations[0], user_a) is None
    assert (await repo.get_owned(conversations[1], owners[1][0])).id == conversations[1]
