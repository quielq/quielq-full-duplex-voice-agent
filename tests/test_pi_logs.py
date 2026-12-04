"""Copying the Pi's event logs to the Mac (ADR-060). No network."""

from bench import pi_logs


def test_only_event_logs_come_over_and_nothing_is_deleted(tmp_path):
    argv = pi_logs.rsync_command("raspberrypi.local", tmp_path)
    assert argv[:2] == ["rsync", "-a"] and "--delete" not in " ".join(argv)
    assert argv.index("--include=events-*.jsonl") < argv.index("--exclude=*")
    assert argv[-2] == "raspberrypi.local:quielq-full-duplex-voice-agent/logs/" and argv[-1] == f"{tmp_path}/"


def test_the_copied_names_are_read_from_rsync_itemize_lines():
    out = (">f+++++++++ events-20261204-233933-36c59b.jsonl\n"
           ">f.st...... events-20261204-224540-f9e795.jsonl\n"
           "cd+++++++++ ./\n"
           ".f          events-20261101-000000-aaaaaa.jsonl\n")
    assert pi_logs.copied(out) == ["events-20261204-233933-36c59b.jsonl", "events-20261204-224540-f9e795.jsonl"]


def test_a_pi_that_is_off_is_said_plainly(monkeypatch, capsys):
    class Done:
        returncode, stdout = 255, ""
        stderr = "ssh: connect to host raspberrypi.local port 22: Host is down\nrsync error: unexplained error"

    monkeypatch.setattr(pi_logs.subprocess, "run", lambda *a, **k: Done())
    assert pi_logs.main([]) == 1
    assert "Is the Pi on" in capsys.readouterr().err
