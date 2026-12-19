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
