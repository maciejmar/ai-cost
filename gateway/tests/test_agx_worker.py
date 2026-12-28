import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "collector"))
import agx_worker as w  # noqa: E402

CTX = {
    "run_id": "r1", "account_key": "claude-pro", "product": "claude", "mode": "start", "reason": "window",
    "deadline": "2030-01-01T00:00:00+00:00",
    "task": {"id": "t", "key": "T-280", "title": "Specyfikacja MVP", "description": "Spisać spec", "kind": "spec",
             "effort": "S"},
    "idea": {"key": "APP-28", "title": "Agent cen", "description": "Porównanie cen", "audience": "kupujący"},
    "spec": {"markdown": "# APP-28 spec\n", "status": "draft"},
}


def test_parse_status_takes_last_marker():
    assert w.parse_status("Zrobiłem X.\nSTATUS: CONTINUE") == ("continue", "")
    assert w.parse_status("STATUS: DONE\n...\nSTATUS: BLOCKED: brak dostępu do RCN") == ("blocked", "brak dostępu do RCN")
    assert w.parse_status("bez statusu") == (None, "")
    assert w.summary_of("Podsumowanie.\nSTATUS: DONE") == "Podsumowanie."


def test_limit_detection():
    assert w.hit_limit("Claude AI usage limit reached|1734567890")
    assert not w.hit_limit("Wszystko poszło dobrze")


def test_prepare_creates_repo_branch_and_spec(tmp_path):
    path, branch = w.prepare(CTX, tmp_path)
    assert branch == "agx/APP-28" and w.git(path, "branch", "--show-current") == "agx/APP-28"
    assert (path / "SPEC.md").read_text(encoding="utf-8") == "# APP-28 spec\n"
    assert "git push" in (path / "AGENTS.md").read_text(encoding="utf-8")
    assert w.git(path, "status", "--porcelain") == ""
    # druga sesja: ta sama gałąź, nowa wersja specyfikacji = nowy commit
    w.prepare({**CTX, "spec": {"markdown": "# v2\n", "status": "accepted"}}, tmp_path)
    assert "accepted" in w.git(path, "log", "-1", "--format=%s")


def test_prepare_clones_source_repo_and_sets_target_remote(tmp_path, monkeypatch):
    src = tmp_path / "artex-plus"
    src.mkdir()
    w.git(src, "init", "-b", "master")
    (src / "AGENTS.md").write_text("# Zasady projektu\n", encoding="utf-8")
    (src / "app.py").write_text("print('hi')\n", encoding="utf-8")
    w.git(src, "add", "-A")
    w.git(src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    monkeypatch.setattr(w, "PUBLIC_REPO", __import__("re").compile(".+"))   # lokalny „publiczny” repo w teście
    idea = {**CTX["idea"], "key": "APP-77", "source_repo": str(src), "target_repo": "git@github.com:me/finder.git"}
    path, branch = w.prepare({**CTX, "idea": idea}, tmp_path / "apps")
    assert (path / "app.py").exists() and branch == "agx/APP-77"
    assert w.git(path, "remote", "get-url", "upstream") == str(src)
    assert w.git(path, "remote", "get-url", "origin") == "git@github.com:me/finder.git"
    rules = (path / "AGENTS.md").read_text(encoding="utf-8")
    assert rules.startswith("# Zasady projektu") and "git push" in rules     # zasady AGX dopisane, nie zastąpione
    assert "na bazie" in w.git(path, "log", "-1", "master", "--format=%s") and w.git(path, "status", "--porcelain") == ""
    assert "Kod startowy" in w.build_prompt({**CTX, "idea": idea}, 30) and "remote `origin`" in w.build_prompt(
        {**CTX, "idea": idea}, 30)
    # zmiana repo docelowego → nowy adres origin przy kolejnej sesji
    w.prepare({**CTX, "idea": {**idea, "target_repo": "https://github.com/me/finder2"}}, tmp_path / "apps")
    assert w.git(path, "remote", "get-url", "origin") == "https://github.com/me/finder2"


def test_source_repo_must_be_public_https_and_folder_must_match(tmp_path):
    import pytest
    for bad in ("https://user:token@github.com/x/y", "file:///c/x", "git@github.com:x/y.git"):
        with pytest.raises(RuntimeError, match="publicznym"):
            w.clone_source(bad, tmp_path / "x")
    w.prepare(CTX, tmp_path)                                  # folder bez repo startowego
    with pytest.raises(RuntimeError, match="zmień jego nazwę"):
        w.prepare({**CTX, "idea": {**CTX["idea"], "source_repo": "https://github.com/x/y"}}, tmp_path)


def test_prepare_refuses_dirty_folder(tmp_path):
    path, _ = w.prepare(CTX, tmp_path)
    (path / "moje.txt").write_text("praca użytkownika", encoding="utf-8")
    try:
        w.prepare(CTX, tmp_path)
        raise AssertionError("powinno odmówić")
    except RuntimeError as exc:
        assert "niezacommitowane" in str(exc)


def test_prompt_and_commands_are_safe(tmp_path):
    prompt = w.build_prompt(CTX, 55)
    assert "T-280" in prompt and "55 minut" in prompt and "STATUS: DONE" in prompt and "git push" in prompt
    cmd, _ = w.agent_command(CTX, tmp_path, {"key": "claude-pro", "home": "~/.claude"}, {"claude_exe": "claude"},
                             tmp_path / "l.txt")
    assert cmd[:2] == ["claude", "-p"] and "dontAsk" in cmd and "Bash(git push:*)" in cmd
    assert not any(t.startswith("Bash(npm") for t in cmd)          # spec: bez uruchamiania poleceń
    build = {**CTX, "task": {**CTX["task"], "kind": "build"}}
    cmd, _ = w.agent_command(build, tmp_path, {"key": "claude-pro"}, {"claude_exe": "claude"}, tmp_path / "l.txt")
    assert "Bash(npm:*)" in cmd


def test_final_text_reads_claude_json(tmp_path):
    log = tmp_path / "o.log"
    log.write_text("szum\n" + json.dumps({"type": "result", "result": "Gotowe.\nSTATUS: DONE"}) + "\n", encoding="utf-8")
    assert w.final_text("claude", log, tmp_path / "none") == "Gotowe.\nSTATUS: DONE"


def test_question_status_and_live_prompt():
    assert w.parse_status("Którą bazę wybrać: A czy B?\nSTATUS: QUESTION") == ("question", "")
    assert "STATUS: QUESTION" in w.build_prompt(CTX, 30, live=True)
    assert "QUESTION" not in w.build_prompt(CTX, 30)


def test_claude_stream_events_for_live_view():
    ev = w.claude_events({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Czytam spec."},
        {"type": "tool_use", "name": "Bash", "input": {"command": "npm test"}},
        {"type": "tool_use", "name": "TodoWrite", "input": {"todos": [{"content": "A", "status": "completed"},
                                                                      {"content": "B", "status": "pending"}]}}]}})
    assert ev == [("assistant", "", "Czytam spec."), ("tool", "Bash", "npm test"), ("tool", "TodoWrite", "[x] A\n[ ] B")]
    res = w.claude_events({"type": "user", "message": {"content": [
        {"type": "tool_result", "is_error": True, "content": [{"type": "text", "text": "x" * 3000}]}]}})
    assert res[0][:2] == ("tool_result", "błąd") and len(res[0][2]) <= 1501


def test_codex_stream_events_for_live_view():
    assert w.codex_events({"type": "item.started", "item": {"type": "command_execution", "command": "dir"}}) == \
        [("tool", "Polecenie", "dir")]
    assert w.codex_events({"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}}) == \
        [("assistant", "", "OK")]
    assert w.codex_events({"type": "item.completed", "item": {
        "type": "command_execution", "aggregated_output": "boom", "exit_code": 1}}) == [("tool_result", "kod 1", "boom")]
    assert w.codex_events({"type": "item.completed", "item": {"type": "reasoning", "text": "..."}}) == []


def test_commands_start_then_resume_session(tmp_path):
    first, _ = w.agent_command(CTX, tmp_path, {"key": "claude-pro"}, {"claude_exe": "claude"}, tmp_path / "l", "s-1")
    again, _ = w.agent_command(CTX, tmp_path, {"key": "claude-pro"}, {"claude_exe": "claude"}, tmp_path / "l", "s-1",
                               resume=True)
    assert first[2:4] == ["--session-id", "s-1"] and again[2:4] == ["--resume", "s-1"] and "stream-json" in again


FAKE_CLI = r'''
import json, sys
prompt = sys.stdin.read()
resumed = "--resume" in sys.argv
print(json.dumps({"type": "system", "subtype": "init", "model": "fake"}))
if not resumed:
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "SPEC.md"}}]}}))
    text = "Którą bazę wybrać: SQLite czy Postgres?\nSTATUS: QUESTION"
else:
    open("wybor.txt", "w").write(prompt)
    text = "Zrobione na wybranej bazie.\nSTATUS: DONE"
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}))
print(json.dumps({"type": "result", "result": text}))
'''


def test_live_conversation_question_answer_and_finish(tmp_path, monkeypatch):
    fake = tmp_path / "fake_cli.py"
    fake.write_text(FAKE_CLI, encoding="utf-8")
    real = w.agent_command

    def cmd(ctx, path, account, cfg, last, session=None, resume=False):
        c, env = real(ctx, path, account, {"claude_exe": "claude"}, last, session, resume)
        return [sys.executable, str(fake), *c[1:]], env

    calls = []

    def fake_api(config, path, body):
        calls.append(body)
        if path.endswith("/live"):
            waiting = body.get("phase") == "waiting"
            msgs = [{"text": "Postgres", "interrupt": False}] if waiting and not any(
                c.get("phase") == "waiting" for c in calls[:-1]) else []
            return {"messages": msgs, "stop": False, "deadline": "2030-01-01T00:00:00+00:00"}
        return {}

    monkeypatch.setattr(w, "agent_command", cmd)
    monkeypatch.setattr(w, "api", fake_api)
    monkeypatch.setattr(w, "WAIT_AFTER_S", 0)              # po DONE nie czekamy w teście
    monkeypatch.setattr(w, "WORKER_DIR", tmp_path / "wd")
    config = {"accounts": [{"key": "claude-pro", "type": "claude"}],
              "worker": {"apps_dir": str(tmp_path / "apps")}}
    result = w.execute(config, {**CTX, "live": True})
    assert result["status"] == "done" and result["commits"] == 1
    sent = [e for c in calls for e in c.get("events", [])]
    assert ("tool", "Read", "SPEC.md") in [(e["kind"], e["title"], e["body"]) for e in sent]
    assert any("SQLite czy Postgres" in e["body"] for e in sent if e["kind"] == "assistant")
    repo = tmp_path / "apps" / "APP-28"
    assert "Postgres" in (repo / "wybor.txt").read_text()          # odpowiedź właściciela dotarła do wznowionej sesji


def test_without_live_nothing_is_sent(tmp_path, monkeypatch):
    fake = tmp_path / "fake_cli.py"
    fake.write_text(FAKE_CLI, encoding="utf-8")
    real = w.agent_command
    monkeypatch.setattr(w, "agent_command", lambda ctx, path, account, cfg, last, session=None, resume=False: (
        [sys.executable, str(fake), *real(ctx, path, account, {"claude_exe": "claude"}, last, session, resume)[0][1:]],
        dict(__import__("os").environ)))
    monkeypatch.setattr(w, "api", lambda *a: (_ for _ in ()).throw(AssertionError("bez podglądu nic nie wysyłamy")))
    monkeypatch.setattr(w, "WORKER_DIR", tmp_path / "wd")
    result = w.execute({"accounts": [{"key": "claude-pro", "type": "claude"}],
                        "worker": {"apps_dir": str(tmp_path / "apps")}}, CTX)
    assert result["status"] == "blocked" and "pytanie" in result["summary"]


def test_codex_gets_windows_sandbox_only_without_own_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(w.os, "name", "nt")
    assert w.windows_sandbox(tmp_path) == ["-c", 'windows.sandbox="unelevated"']
    (tmp_path / "config.toml").write_text('model = "x"\n\n[windows]\nsandbox = "elevated"\n', encoding="utf-8")
    assert w.windows_sandbox(tmp_path) == []


def test_clip_drops_nul_and_lone_surrogates():
    assert w.clip("a\x00b\ud800c", 10) == "ab?c"


def test_container_mode_widens_tools_and_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "IN_CONTAINER", True)
    build = {**CTX, "task": {**CTX["task"], "kind": "build"}}
    cmd, _ = w.agent_command(build, tmp_path, {"key": "claude-pro"}, {"claude_exe": "claude"}, tmp_path / "l.txt")
    allowed = cmd[cmd.index("--allowedTools") + 1:]
    assert "Bash" in allowed and "Bash(git push:*)" in cmd[cmd.index("--disallowedTools") + 1:]
    cmd, _ = w.agent_command({**build, "product": "codex"}, tmp_path,
                             {"key": "chatgpt-plus", "type": "codex", "home": str(tmp_path)},
                             {"codex_exe": "codex"}, tmp_path / "l.txt")
    assert cmd[cmd.index("-s") + 1] == "danger-full-access"
    assert "kontenerze Docker" in w.build_prompt(CTX, 30)


def test_host_mode_keeps_folder_sandbox(tmp_path):
    assert not w.IN_CONTAINER
    cmd, _ = w.agent_command({**CTX, "product": "codex"}, tmp_path,
                             {"key": "chatgpt-plus", "type": "codex", "home": str(tmp_path)},
                             {"codex_exe": "codex"}, tmp_path / "l.txt")
    assert cmd[cmd.index("-s") + 1] == "workspace-write"
    assert "kontenerze Docker" not in w.build_prompt(CTX, 30)


def test_final_text_never_returns_raw_json(tmp_path):
    log = tmp_path / "r.log"
    log.write_text('{"type":"assistant","message":{"content":[{"type":"text","text":"Zbudowane, testy dalej."}]}}\n'
                   '{"type":"system","subtype":"permission_denied","message":"denied"}\n', encoding="utf-8")
    assert w.final_text("claude", log, tmp_path / "x") == "Zbudowane, testy dalej."
    log.write_text('{"type":"system","subtype":"permission_denied"}\n', encoding="utf-8")
    assert w.final_text("claude", log, tmp_path / "x") == w.NO_SUMMARY
    assert w.final_text("codex", log, tmp_path / "x") == w.NO_SUMMARY


def test_container_allows_local_curl_but_not_push(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "IN_CONTAINER", True)
    build = {**CTX, "task": {**CTX["task"], "kind": "build"}}
    cmd, _ = w.agent_command(build, tmp_path, {"key": "claude-pro"}, {"claude_exe": "claude"}, tmp_path / "l.txt")
    denied = cmd[cmd.index("--disallowedTools") + 1:cmd.index("--allowedTools")]
    assert "Bash(curl:*)" not in denied and "Bash(git push:*)" in denied and "Bash(ssh:*)" in denied


def test_prepare_ignores_crlf_only_spec_difference(tmp_path):
    ctx = {**CTX, "idea": {**CTX["idea"]}}
    path, _ = w.prepare(ctx, tmp_path)
    (path / "SPEC.md").write_bytes(CTX["spec"]["markdown"].replace("\n", "\r\n").encode())
    w.git(path, "config", "core.autocrlf", "input")
    w.git(path, "add", "-A")
    w.git(path, "commit", "-m", "crlf", check=False)
    assert w.prepare(ctx, tmp_path)[0] == path
