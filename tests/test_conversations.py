"""One list of every chat, from every client, and picking one."""

import json
import socket
from datetime import datetime, timedelta, timezone

import pytest

from liaison import capture, conversations
from liaison.schema import Entry
from liaison.store import Store


def _at(i, seconds=0):
    """Strictly increasing timestamps, however long the chat."""
    return (datetime(2026, 10, 20, 10, 0, seconds, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat()


def claude_transcript(path, session, turns, title=None, cwd="/work/alpha", replies=None):
    """Person turns, each answered by a tool call (no visible text) unless `replies` says otherwise."""
    rows = []
    for i, text in enumerate(turns):
        rows.append(
            {
                "type": "user",
                "uuid": f"{session}-{i}",
                "sessionId": session,
                "cwd": cwd,
                "timestamp": _at(i),
                "message": {"content": text},
            }
        )
        reply = replies[i] if replies and i < len(replies) else None
        content = (
            [{"type": "text", "text": reply}]
            if reply
            else [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]
        )
        rows.append(
            {
                "type": "assistant",
                "uuid": f"a{session}-{i}",
                "sessionId": session,
                "cwd": cwd,
                "timestamp": _at(i, 30),
                "message": {"model": "claude-x", "content": content},
            }
        )
    if title:
        rows.append({"type": "ai-title", "sessionId": session, "aiTitle": title})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def codex_transcript(path, session, turns, cwd="/work/beta"):
    rows = [{"type": "session_meta", "payload": {"id": session, "cwd": cwd}, "timestamp": "2026-10-20T09:00:00Z"}]
    for i, text in enumerate(turns):
        rows.append(
            {
                "type": "response_item",
                "ordinal": i,
                "timestamp": f"2026-10-20T09:0{i}:00Z",
                "payload": {"id": f"{session}-{i}", "role": "user", "content": [{"type": "input_text", "text": text}]},
            }
        )
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("LIAISON_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return tmp_path / "home"


def test_a_clients_own_title_names_the_conversation(home, tmp_path):
    f = claude_transcript(
        tmp_path / "s1.jsonl", "s1", ["how do I shard the table", "and rebalance?"], title="Sharding the orders table"
    )
    capture.capture(f, agent="claude-code", store=Store("alpha"))
    (c,) = conversations.gather()
    assert c.title == "Sharding the orders table" and c.client == "claude-code" and c.turns == 2
    assert c.workspace == "alpha"


def test_without_a_title_the_first_message_stands_in_until_a_real_one_arrives(home, tmp_path):
    f = tmp_path / "s2.jsonl"
    claude_transcript(f, "s2", ["please review the billing retry logic"])
    capture.capture(f, agent="claude-code", store=Store("alpha"))
    assert conversations.gather()[0].title == "please review the billing retry logic"
    claude_transcript(f, "s2", ["please review the billing retry logic"], title="Billing retry review")
    capture.capture(f, agent="claude-code", store=Store("alpha"))
    assert [c.title for c in conversations.gather()] == ["Billing retry review"]
    claude_transcript(f, "s2", ["please review the billing retry logic"])  # title row gone: keep the real one
    capture.capture(f, agent="claude-code", store=Store("alpha"))
    assert conversations.gather()[0].title == "Billing retry review"
    # superseded, not edited: the log keeps every title it ever had
    titles = [e.title for e in Store("alpha").all() if e.kind == "conversation"]
    assert titles == ["please review the billing retry logic", "Billing retry review"]


def test_codex_conversations_get_their_session_and_thread_name(home, tmp_path):
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "session_index.jsonl").write_text(
        json.dumps({"id": "019f-abc", "thread_name": "Fix Seer loading issue"}) + "\n", encoding="utf-8"
    )
    f = codex_transcript(tmp_path / "rollout.jsonl", "019f-abc", ["the loader hangs on boot"])
    capture.capture(f, agent="codex", store=Store("beta"))
    (c,) = conversations.gather()
    assert c.title == "Fix Seer loading issue" and c.client == "codex" and c.session == "019f-abc"


def test_upgrading_does_not_save_old_codex_turns_twice(home, tmp_path):
    """Before this change every Codex turn had an empty session and shared one
    watermark. That watermark must still be honoured."""
    f = codex_transcript(tmp_path / "rollout.jsonl", "019f-abc", ["first thing", "second thing"])
    store = Store("beta")
    capture._save_mark(store, "", {"019f-abc-0", "019f-abc-1"})  # what the old version left behind
    assert capture.capture(f, agent="codex", store=store) == []
    assert [e for e in store.all() if e.kind == "transcript"] == []


def test_every_client_appears_in_one_list_newest_first(home, tmp_path):
    claude_transcript(tmp_path / "a.jsonl", "sa", ["older chat"], title="Older")
    codex_transcript(tmp_path / "b.jsonl", "sb", ["newer chat"])
    capture.capture(tmp_path / "a.jsonl", agent="claude-code", store=Store("alpha"))
    capture.capture(tmp_path / "b.jsonl", agent="codex", store=Store("beta"))
    got = conversations.gather()
    assert {c.client for c in got} == {"codex", "claude-code"}
    assert [c.last_at for c in got] == sorted((c.last_at for c in got), reverse=True)  # newest first
    assert len({c.id for c in got}) == 2


def test_picking_by_id_prefix_or_by_words(home, tmp_path):
    claude_transcript(tmp_path / "a.jsonl", "sa", ["x"], title="Sharding the orders table")
    claude_transcript(tmp_path / "b.jsonl", "sb", ["y"], title="Sharding the users table")
    capture.capture(tmp_path / "a.jsonl", agent="claude-code", store=Store("alpha"))
    capture.capture(tmp_path / "b.jsonl", agent="claude-code", store=Store("alpha"))
    got = conversations.gather()
    target = next(c for c in got if "orders" in c.title)
    assert conversations.find(got, target.id) == [target]
    assert conversations.find(got, target.id[:5]) == [target]
    assert conversations.find(got, "orders") == [target]
    assert len(conversations.find(got, "sharding")) == 2  # ambiguous: caller must ask
    assert conversations.find(got, "nonsense words") == []


def test_resume_lists_conversations_and_resumes_the_chosen_one(home, tmp_path, monkeypatch):
    claude_transcript(
        tmp_path / "a.jsonl", "sa", ["we use optimistic locking on orders", "retry on conflict"], title="Orders locking"
    )
    capture.capture(tmp_path / "a.jsonl", agent="claude-code", store=Store("alpha"))
    Store("beta").append(Entry(workspace="beta", kind="decision", title="Unrelated beta decision"))
    monkeypatch.setenv("LIAISON_WORKSPACE", "beta")  # this client is in another project
    from liaison.server import liaison_resume

    plain = liaison_resume(agent="gemini-cli")
    assert "Your recent conversations" in plain and "Orders locking" in plain
    assert "Last captured conversation" not in plain and "retry on conflict" not in plain
    cid = conversations.gather()[0].id
    out = liaison_resume(agent="gemini-cli", conversation=cid)
    assert 'Resuming the conversation "Orders locking"' in out
    assert "optimistic locking on orders" in out and "retry on conflict" in out
    assert "project `alpha`" in out
    assert "Unrelated beta decision" not in out  # it went to the chat's own project
    assert "Your recent conversations" not in out
    assert "Last captured conversation" not in out
    # The machine name is not recorded, so it cannot appear in a list or a brief.
    host = socket.gethostname()
    assert host not in Store("alpha").log_path.read_text(encoding="utf-8")
    assert host not in plain and host not in out
    assert host not in conversations.describe(conversations.gather())
    from liaison.server import liaison_search

    monkeypatch.setenv("LIAISON_WORKSPACE", "alpha")
    found = liaison_search("Orders locking", kinds="conversation")
    brief = liaison_resume(focus="Orders locking")
    assert "Orders locking" in found and "Orders locking" in brief
    assert host not in found and host not in brief
    assert "Conversation in the folder alpha." in found and '{"cwd"' not in found
    assert "No conversation matches" in liaison_resume(conversation="zzz nothing")


def test_a_chat_from_one_client_can_be_resumed_from_another_by_its_words(home, tmp_path, monkeypatch):
    """Work in Claude, open Gemini in an unrelated directory, see the chat in the
    list, pick it, carry on."""
    f = claude_transcript(
        tmp_path / "s.jsonl",
        "sess-1",
        ["the export job times out after 30s", "try chunking by customer"],
        title="Export job timeouts",
    )
    capture.capture(f, agent="claude-code", store=Store("alpha"))

    monkeypatch.setenv("LIAISON_WORKSPACE", "elsewhere")
    from liaison.server import liaison_resume

    listing = liaison_resume(agent="gemini-cli")  # the first thing a new client does
    assert "Export job timeouts" in listing and "Claude Code" in listing
    cid = conversations.gather()[0].id
    out = liaison_resume(agent="gemini-cli", conversation="export timeouts")
    assert "try chunking by customer" in out and cid in listing


def test_the_resume_excerpt_shows_both_sides_so_a_bare_answer_has_its_question(home, tmp_path):
    f = claude_transcript(
        tmp_path / "a.jsonl",
        "sa",
        ["which approach?", "use the second option"],
        title="Retry design",
        replies=["Two choices: (1) queue it (2) retry inline", None],
    )
    capture.capture(f, agent="claude-code", store=Store("alpha"))
    (c,) = conversations.gather()
    text = conversations.excerpt(c)
    assert "**Assistant**" in text and "(2) retry inline" in text and "use the second option" in text
    assert text.index("which approach?") < text.index("(2) retry inline") < text.index("use the second option")
    assert c.turns == 3


def test_a_long_chat_still_shows_how_it_began_and_where_it_is_now(home, tmp_path):
    turns = [f"question number {i} about the importer" for i in range(40)]
    f = claude_transcript(
        tmp_path / "a.jsonl",
        "sa",
        turns,
        title="Importer",
        replies=[f"answer number {i} " + "detail " * 50 for i in range(40)],
    )
    capture.capture(f, agent="claude-code", store=Store("alpha"))
    (c,) = conversations.gather()
    text = conversations.excerpt(c)
    assert "(opening message)" in text and "question number 0 about" in text
    assert "answer number 39" in text
    assert len(text) < 9000 + 1500
    assert "earlier ones are not shown" in text


def test_a_long_reply_is_shortened_in_the_excerpt_but_whole_in_the_store(home, tmp_path):
    reply = "START " + "middle words " * 300 + " FINAL CONCLUSION"
    f = claude_transcript(tmp_path / "a.jsonl", "sa", ["explain"], title="Long", replies=[reply])
    st = Store("alpha")
    capture.capture(f, agent="claude-code", store=st)
    (c,) = conversations.gather()
    text = conversations.excerpt(c)
    assert "START" in text and "FINAL CONCLUSION" in text and "chars omitted" in text
    stored = next(e for e in st.all() if e.role == "assistant")
    assert stored.body == reply  # nothing lost; only the view is shorter
    assert f"liaison_search `{stored.id}`" in text


def test_legacy_entries_with_no_role_read_as_the_person(home):
    st = Store("alpha")
    st.append(
        Entry(
            workspace="alpha",
            kind="conversation",
            title="Old chat",
            provenance={"agent": "claude-code", "session": "old"},
        )
    )
    st.append(
        Entry(
            workspace="alpha",
            kind="transcript",
            title="what was said",
            body="what was said",
            created_at="2026-10-01T10:00:00+00:00",
            provenance={"agent": "claude-code", "session": "old"},
        )
    )
    (c,) = conversations.gather()
    assert "**You**" in conversations.excerpt(c)


def test_a_completed_turn_is_counted_and_shown_once(home, tmp_path):
    st = Store("alpha")
    prov = {"agent": "claude-code", "session": "s1"}
    st.append(Entry(workspace="alpha", kind="conversation", title="Chat", provenance=prov))
    cut = st.append(
        Entry(
            workspace="alpha",
            kind="transcript",
            title="t",
            body="cut… [9 chars; full text in x]",
            role="user",
            created_at="2026-10-01T10:00:00+00:00",
            provenance=prov,
        )
    )
    st.append(
        Entry(
            workspace="alpha",
            kind="transcript",
            title="t",
            body="the whole thing",
            role="user",
            created_at="2026-10-01T10:00:00+00:00",
            supersedes=cut.id,
            provenance=prov,
        )
    )
    (c,) = conversations.gather()
    text = conversations.excerpt(c)
    assert c.turns == 1 and "the whole thing" in text and "cut…" not in text


def test_an_assistant_only_result_survives_capture_and_resume_from_another_client(home, tmp_path, monkeypatch):
    """The answer lives only in the assistant's reply (the person's next message is
    just "ok do that"), and it has to reach a different client, in a different
    directory, with its words intact."""
    reply = (
        "Root cause: the nightly export holds a lock on orders for the whole run. "
        "Fix: chunk by customer id, 5,000 rows a batch. " + "Evidence line. " * 1000 + "Rollback: set EXPORT_CHUNK=0."
    )
    f = claude_transcript(
        tmp_path / "s.jsonl",
        "sess-1",
        ["why does the export time out", "ok do that"],
        title="Export timeouts",
        replies=[reply, None],
    )
    capture.capture(f, agent="claude-code", store=Store("alpha"))

    monkeypatch.setenv("LIAISON_WORKSPACE", "elsewhere")
    from liaison.server import liaison_resume, liaison_search

    out = liaison_resume(agent="gemini-cli", conversation="export timeouts")
    assert "chunk by customer id" in out and "Rollback: set EXPORT_CHUNK=0" in out and "ok do that" in out
    got = next(e for e in Store("alpha").all() if e.role == "assistant")
    assert got.body == reply
    page = liaison_search(got.id)  # every word is retrievable by id
    assert "Root cause" in page and "continue with liaison_search" in page
    rest = liaison_search(got.id, offset=12000)
    assert "Rollback: set EXPORT_CHUNK=0" in rest


def test_search_lists_the_start_of_a_long_hit_and_the_id_returns_the_whole(home, monkeypatch):
    monkeypatch.setenv("LIAISON_WORKSPACE", "alpha")
    st = Store("alpha")
    body = "needleword " + "padding " * 3000 + "THE-END"
    e = st.append(
        Entry(
            workspace="alpha",
            kind="transcript",
            title="long",
            body=body,
            role="assistant",
            provenance={"agent": "claude-code", "session": "s"},
        )
    )
    from liaison.server import liaison_search

    listing = liaison_search("needleword")
    assert len(listing) < 3000 and "THE-END" not in listing and f"liaison_search `{e.id}`" in listing
    assert "assistant" in listing
    pages, off = "", 0
    while True:
        part = liaison_search(e.id, offset=off)
        pages += part
        if "continue with" not in part:
            break
        off += 12000
    assert "THE-END" in pages


def test_an_older_conversation_entry_keeps_its_machine_name_on_disk_but_never_shows_it(home):
    """Stores written by earlier versions hold a `device` field: left alone on disk, never shown."""
    store = Store("alpha")
    store.append(
        Entry(
            workspace="alpha",
            kind="conversation",
            title="Old chat",
            body=json.dumps({"device": "old-laptop-7", "cwd": "/work/alpha"}),
        )
    )
    assert "old-laptop-7" in store.log_path.read_text(encoding="utf-8")
    (entry,) = store.all()
    assert "old-laptop-7" in entry.body  # unknown fields are preserved
    assert entry.shown_body() == "Conversation in the folder alpha."
    assert "old-laptop-7" not in entry.to_markdown()
    assert "old-laptop-7" not in entry.to_brief_line()


def test_the_folder_name_is_read_from_posix_and_windows_paths(home):
    def shown(cwd):
        return Entry(workspace="a", kind="conversation", title="t", body=json.dumps({"cwd": cwd})).shown_body()

    assert shown("C:\\Users\\me\\invoice-app\\") == "Conversation in the folder invoice-app."
    assert shown("/work/invoice-app/") == "Conversation in the folder invoice-app."
    assert shown("") == "" and shown("/") == ""
    assert Entry(workspace="a", kind="conversation", title="t", body="free text").shown_body() == "free text"
