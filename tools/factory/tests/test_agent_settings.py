import json
from pathlib import Path

SETTINGS = json.loads((Path(__file__).parents[1] / "agent" / "settings.json").read_text())


def test_the_agent_may_run_any_shell_command_it_needs():
    # In dontAsk mode, a Bash form the allow-list doesn't name is refused. The agent needs `cd x && uv run
    # pytest`, `uv --version`, `find`: run 1 of FLA-1 failed on exactly this. The walls are the keyless
    # container and the gate, not a list of command shapes.
    assert "Bash" in SETTINGS["permissions"]["allow"]


def test_the_dangerous_commands_stay_denied():
    deny = set(SETTINGS["permissions"]["deny"])
    for rule in (
        "Bash(git push*)",
        "Bash(git commit*)",
        "Bash(git remote*)",
        "Bash(git config*)",
        "Bash(curl*)",
    ):
        assert rule in deny
    assert {"Edit(.github/**)", "Edit(tools/**)", "Edit(**/AGENTS.md)"} <= deny
