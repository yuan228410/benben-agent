import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "agent", str(Path(__file__).resolve().parents[1] / "benben-agent.py")
)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"ok   {name}")
    else:
        failures.append(name)
        print(f"FAIL {name} {detail}")


root = tempfile.mkdtemp(prefix="config-defaults-")

# ---------- empty config and roundtrip ----------
config = agent.empty_config()
check("version 9", config["version"] == 9, config)
defaults = config["defaults"]
check("defaults budget unlimited time", defaults["budget"]["max_seconds"] == 0, defaults["budget"])
check("defaults budget tool calls 1000", defaults["budget"]["max_tool_calls"] == 1000, defaults["budget"])
check("defaults cwd", defaults["cwd"] is None, defaults)
check("defaults shell", defaults["shell"] == "auto", defaults)
check("defaults memory", defaults["memory"] is False, defaults)
check("defaults web", defaults["web"]["port"] == agent.WEB_PORT, defaults)

# ---------- v7 budget migration ----------
legacy_path = os.path.join(root, "legacy-v7.json")
with open(legacy_path, "w", encoding="utf-8") as handle:
    json.dump({"version": 7, "defaults": {"budget": {
        "max_seconds": 900, "max_tool_calls": 500, "max_model_calls": 0,
    }}}, handle)
migrated = agent.load_config(legacy_path)
check("legacy budget migrated", migrated["defaults"]["budget"] == {
    "max_seconds": 0, "max_tool_calls": 1000, "max_model_calls": 0,
}, migrated["defaults"]["budget"])
persisted = json.load(open(legacy_path, encoding="utf-8"))
check("legacy migration persisted", persisted["version"] == 9 and persisted["defaults"]["budget"]["max_seconds"] == 0, persisted.get("defaults", {}).get("budget"))
custom_path = os.path.join(root, "legacy-custom.json")
with open(custom_path, "w", encoding="utf-8") as handle:
    json.dump({"version": 7, "defaults": {"budget": {
        "max_seconds": 120, "max_tool_calls": 750,
    }}}, handle)
custom = agent.load_config(custom_path)
check("custom budget kept", custom["defaults"]["budget"]["max_seconds"] == 120 and custom["defaults"]["budget"]["max_tool_calls"] == 750, custom["defaults"]["budget"])
check("custom config not rewritten", json.load(open(custom_path, encoding="utf-8"))["version"] == 7)

path = os.path.join(root, "roundtrip.json")
agent.save_config(config, path)
loaded = agent.load_config(path)
check("defaults roundtrip", loaded["defaults"]["budget"]["max_model_calls"] == 0 and "max_steps" not in loaded["defaults"], loaded["defaults"])
check("defaults web roundtrip", loaded["defaults"]["web"]["host"] == "127.0.0.1")
check("defaults saved", "defaults" in json.load(open(path, encoding="utf-8")))

missing_path = os.path.join(root, "created.json")
check("ensure creates", agent.ensure_config_file(agent.empty_config(), missing_path) is True)
check("ensure file exists", os.path.exists(missing_path))
check("ensure does not rewrite", agent.ensure_config_file(agent.empty_config(), missing_path) is False)

# ---------- v8 max_steps 折进 budget.max_model_calls ----------
mig_legacy = os.path.join(root, "legacy-v8-steps.json")
with open(mig_legacy, "w", encoding="utf-8") as handle:
    json.dump({"version": 8, "defaults": {
        "max_steps": 100,
        "budget": {"max_seconds": 0, "max_tool_calls": 1000, "max_model_calls": 0},
    }}, handle)
migrated_steps = agent.load_config(mig_legacy)
check("legacy max_steps default folds to unlimited",
      migrated_steps["defaults"]["budget"]["max_model_calls"] == 0
      and "max_steps" not in migrated_steps["defaults"], migrated_steps["defaults"])
check("model-call budget is the only call limit key",
      "max_steps" not in migrated_steps["defaults"]
      and sorted(migrated_steps["defaults"]["budget"])
      == ["max_model_calls", "max_seconds", "max_tool_calls"],
      (sorted(migrated_steps["defaults"]),
       sorted(migrated_steps["defaults"].get("budget") or {})))

mig_custom = os.path.join(root, "legacy-v8-custom-steps.json")
with open(mig_custom, "w", encoding="utf-8") as handle:
    json.dump({"version": 8, "defaults": {"max_steps": 37}}, handle)
custom_steps = agent.load_config(mig_custom)
check("customized max_steps value is kept",
      custom_steps["defaults"]["budget"]["max_model_calls"] == 37,
      custom_steps["defaults"]["budget"])
check("migration is written back once",
      json.load(open(mig_custom, encoding="utf-8"))["defaults"]["budget"]["max_model_calls"] == 37
      and "max_steps" not in json.load(open(mig_custom, encoding="utf-8"))["defaults"])
fresh = agent.load_config(mig_custom)
check("reloading a migrated config is stable",
      fresh["defaults"]["budget"]["max_model_calls"] == 37, fresh["defaults"]["budget"])

# ---------- invalid defaults fallback ----------
invalid_path = os.path.join(root, "invalid.json")
with open(invalid_path, "w", encoding="utf-8") as handle:
    json.dump({
        "version": 2,
        "connections": {},
        "defaults": {
            "timeout": -1,
            "shell": "",
            "reasoning": "not-a-reasoning",
            "memory_daily_time": "25:00",
            "memory": True,
            "web": {"host": "", "port": 99999},
        },
    }, handle)
with open(os.devnull, "w") as devnull:
    import contextlib
    with contextlib.redirect_stderr(devnull):
        invalid = agent.load_config(invalid_path)
check("invalid timeout fallback", invalid["defaults"]["timeout"] == 120.0, invalid["defaults"])
check("invalid shell fallback", invalid["defaults"]["shell"] == "auto", invalid["defaults"])
check("invalid reasoning fallback", invalid["defaults"]["reasoning"] is None, invalid["defaults"])
check("invalid daily time fallback", invalid["defaults"]["memory_daily_time"] is None, invalid["defaults"])
check("valid memory kept", invalid["defaults"]["memory"] is True, invalid["defaults"])
check("invalid web fallback", invalid["defaults"]["web"]["port"] == agent.WEB_PORT, invalid["defaults"])
check("invalid web host fallback", invalid["defaults"]["web"]["host"] == "127.0.0.1", invalid["defaults"])


# ---------- resolve settings precedence ----------
class Args:
    cwd = None
    shell = None
    shell_enabled = None
    shell_fallback = None
    confirm = None
    thinking = None
    reasoning = None
    timeout = None
    temperature = None
    max_tokens = None
    plain = None
    verbose_tools = None
    skills = None
    only_own_skills = None
    skill_scripts = None
    schedule = None
    memory = None
    memory_daily = None
    memory_daily_time = None
    host = None
    port = None


resolved_config = agent.empty_config()
resolved_config["defaults"].update({
    "cwd": "/tmp/config-cwd",
    "shell": "bash",
    "confirm": True,
    "thinking": True,
    "timeout": 5.5,
    "skills": True,
    "skill_scripts": False,
    "memory": True,
    "memory_daily": True,
    "memory_daily_time": "23:50",
    "web": {"host": "0.0.0.0", "port": 9999},
})
resolved = Args()
agent.resolve_settings(resolved, resolved_config)
check("resolve cwd", resolved.cwd == "/tmp/config-cwd", resolved.cwd)
check("resolve shell", resolved.shell == "bash", resolved.shell)
check("resolve confirm", resolved.confirm is True)
check("resolve timeout", resolved.timeout == 5.5)
check("resolve skills", resolved.skills is True)
check("resolve scripts", resolved.skill_scripts is False)
check("resolve memory", resolved.memory is True)
check("resolve daily time", resolved.memory_daily_time == "23:50")
check("resolve web", resolved.host == "0.0.0.0" and resolved.port == 9999)

override = Args()
override.cwd = "/cli-cwd"
override.memory = False
agent.resolve_settings(override, resolved_config)
check("cli cwd wins", override.cwd == "/cli-cwd")
check("cli memory wins", override.memory is False)

# ---------- every default is picked when no CLI flag is given ----------
full_config = agent.empty_config()
full_config["defaults"].update({
    "cwd": "/tmp/config-all-cwd",
    "shell": "bash",
    "shell_enabled": False,
    "shell_fallback": False,
    "confirm": True,
    "thinking": True,
    "reasoning": "low",
    "plan_mode": True,
    "timeout": 33.0,
    "temperature": 0.2,
    "max_tokens": 1234,
    "plain": True,
    "verbose_tools": True,
    "skills": True,
    "only_own_skills": True,
    "skill_scripts": False,
    "schedule": True,
    "memory": True,
    "memory_daily": True,
    "memory_daily_time": "22:30",
    "auto_compact": {
        "enabled": True,
        "level": "aggressive",
        "threshold": 70,
        "target_ratio": 40,
        "keep": 3,
    },
    "idle_compact": {
        "enabled": True,
        "minutes": 15,
        "level": "normal",
        "min_context_percent": 30,
        "min_messages": 8,
    },
    "command_timeout": 15,
    "max_command_timeout": 120,
    "stream": False,
    "stream_idle_timeout": 123,
    "stream_flush_ms": 9,
    "debug_stream": True,
    "mcp": True,
    "mcp_timeout": 33,
    "web": {"host": "0.0.0.0", "port": 9999},
})
full = Args()
agent.resolve_settings(full, full_config)
check("all cwd", full.cwd == "/tmp/config-all-cwd", full.cwd)
check("all shell", full.shell == "bash", full.shell)
check("all shell enabled", full.shell_enabled is False, full.shell_enabled)
check("all shell fallback", full.shell_fallback is False, full.shell_fallback)
check("all confirm", full.confirm is True, full.confirm)
check("all thinking", full.thinking is True, full.thinking)
check("all reasoning", full.reasoning == "low", full.reasoning)
check("all plan", full.plan_mode is True, full.plan_mode)
check("all timeout", full.timeout == 33.0, full.timeout)
check("all temperature", full.temperature == 0.2, full.temperature)
check("all tokens", full.max_tokens == 1234, full.max_tokens)
check("all plain", full.plain is True, full.plain)
check("all verbose", full.verbose_tools is True, full.verbose_tools)
check("all skills", full.skills is True, full.skills)
check("all only own", full.only_own_skills is True, full.only_own_skills)
check("all scripts", full.skill_scripts is False, full.skill_scripts)
check("all schedule", full.schedule is True, full.schedule)
check("all memory", full.memory is True, full.memory)
check("all daily", full.memory_daily is True, full.memory_daily)
check("all daily time", full.memory_daily_time == "22:30", full.memory_daily_time)
check("all auto compact", full.auto_compact_enabled is True, full.auto_compact_enabled)
check("all auto level", full.auto_compact_level == "aggressive", full.auto_compact_level)
check("all auto threshold", full.auto_compact_threshold == 70, full.auto_compact_threshold)
check("all auto target", full.auto_compact_target == 40, full.auto_compact_target)
check("all auto keep", full.auto_compact_keep == 3, full.auto_compact_keep)
check("all idle compact", full.idle_compact_enabled is True, full.idle_compact_enabled)
check("all idle minutes", full.idle_compact_minutes == 15, full.idle_compact_minutes)
check("all idle level", full.idle_compact_level == "normal", full.idle_compact_level)
check("all idle percent", full.idle_compact_min_percent == 30, full.idle_compact_min_percent)
check("all idle messages", full.idle_compact_min_messages == 8, full.idle_compact_min_messages)
check("all command timeout", full.command_timeout == 15, full.command_timeout)
check("all max command", full.max_command_timeout == 120, full.max_command_timeout)
check("all stream", full.stream is False, full.stream)
check("all idle timeout", full.stream_idle_timeout == 123, full.stream_idle_timeout)
check("all flush", full.stream_flush_ms == 9, full.stream_flush_ms)
check("all debug", full.debug_stream is True, full.debug_stream)
check("all mcp", full.mcp is True, full.mcp)
check("all mcp timeout", full.mcp_timeout == 33, full.mcp_timeout)
check("all host", full.host == "0.0.0.0", full.host)
check("all port", full.port == 9999, full.port)

full_override = Args()
full_override.confirm = False
full_override.skills = False
full_override.stream = True
agent.resolve_settings(full_override, full_config)
check("all cli confirm", full_override.confirm is False, full_override.confirm)
check("all cli skills", full_override.skills is False, full_override.skills)
check("all cli stream", full_override.stream is True, full_override.stream)

strict_errors = []
agent._normalize_defaults(
    {
        "timeout": -1,
        "shell": "",
        "reasoning": "bad",
    },
    strict_errors,
)
check("strict defaults collect errors", len(strict_errors) >= 3, strict_errors)

# ---------- CLI creates defaults ----------
agent_path = str(Path(__file__).resolve().parents[1] / "benben-agent.py")


def run_agent(home, workspace, args, user_input, config_path=None):
    env = dict(
        os.environ,
        HOME=home,
        BENBEN_CONFIG=config_path or os.path.join(home, ".benben-agent", "config.json"),
    )
    return subprocess.run(
        [
            sys.executable,
            agent_path,
            "--no-env",
            "--base-url",
            "http://127.0.0.1:1/v1",
            "--api-key",
            "k",
            "-m",
            "m",
            "--shell",
            "auto",
            *args,
        ],
        input=user_input,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        cwd=workspace,
        timeout=40,
    )


home1 = tempfile.mkdtemp(prefix="config-cli-")
workspace1 = tempfile.mkdtemp(prefix="config-cli-ws-")
result = run_agent(home1, workspace1, [], "/status\n/exit\n")
config_path1 = os.path.join(home1, ".benben-agent", "config.json")
check("cli default config created", os.path.isfile(config_path1), result.stderr[-500:])
written = json.load(open(config_path1, encoding="utf-8"))
check("cli default version", written["version"] == 9, written)
check("cli default budget model calls", written["defaults"]["budget"]["max_model_calls"] == 0, written["defaults"])
check("cli default memory", written["defaults"]["memory"] is False, written["defaults"])
check("cli status memory off", "memory: off" in result.stdout, result.stdout[-800:])

# ---------- config defaults applied, CLI overrides ----------
home2 = tempfile.mkdtemp(prefix="config-apply-")
workspace2 = tempfile.mkdtemp(prefix="config-apply-ws-")
config_path2 = os.path.join(home2, ".benben-agent", "config.json")
os.makedirs(os.path.dirname(config_path2), exist_ok=True)
base = agent.empty_config()
base["defaults"].update({
    "cwd": workspace2,
    "memory": True,
    "thinking": True,
})
with open(config_path2, "w", encoding="utf-8") as handle:
    json.dump(base, handle, ensure_ascii=False)
result = run_agent(home2, workspace2, [], "/status\n/exit\n")
check("config memory applied", "memory: on" in result.stdout, result.stdout[-1000:])
check("config thinking applied", "thinking: on" in result.stdout, result.stdout[-1000:])
check("config cwd applied", f"workspace: {os.path.realpath(workspace2)}" in result.stdout, result.stdout[-1000:])

result = run_agent(home2, workspace2, ["--no-memory", "--no-thinking"], "/status\n/exit\n")
check("cli memory override", "memory: off" in result.stdout, result.stdout[-1000:])
check("cli thinking override", "thinking: off" in result.stdout, result.stdout[-1000:])

# ---------- /config save ----------
home3 = tempfile.mkdtemp(prefix="config-save-")
workspace3 = tempfile.mkdtemp(prefix="config-save-ws-")
config_path3 = os.path.join(home3, ".benben-agent", "config.json")
# model-call budget is a config-only value; seed it instead of a flag.
os.makedirs(os.path.dirname(config_path3), exist_ok=True)
json.dump({"version": 8, "defaults": {"budget": {"max_model_calls": 7}}},
          open(config_path3, "w", encoding="utf-8"))
result = run_agent(
    home3,
    workspace3,
    ["--memory", "--thinking"],
    "/config save\n/exit\n",
)
check("config save exit", result.returncode == 0, result.stderr[-500:])
saved = json.load(open(config_path3, encoding="utf-8"))["defaults"]
check("config save memory", saved["memory"] is True, saved)
check("config save thinking", saved["thinking"] is True, saved)
check("config save model calls", saved["budget"]["max_model_calls"] == 7, saved["budget"])
check("config save cwd", saved["cwd"] == os.path.realpath(workspace3), saved)
check("config save skill scripts", saved["skill_scripts"] is True, saved)

# ---------- --no-config does not create ----------
home4 = tempfile.mkdtemp(prefix="config-none-")
workspace4 = tempfile.mkdtemp(prefix="config-none-ws-")
result = run_agent(home4, workspace4, ["--no-config"], "/exit\n")
check("no-config exit", result.returncode == 0, result.stderr[-500:])
check(
    "no-config does not create",
    not os.path.exists(os.path.join(home4, ".benben-agent", "config.json")),
)

# ---------- explicit negative overrides config ----------
home5 = tempfile.mkdtemp(prefix="config-neg-")
workspace5 = tempfile.mkdtemp(prefix="config-neg-ws-")
config_path5 = os.path.join(home5, ".benben-agent", "config.json")
os.makedirs(os.path.dirname(config_path5), exist_ok=True)
neg = agent.empty_config()
neg["defaults"].update({
    "memory": True,
    "memory_daily": True,
    "memory_daily_time": "23:50",
    "thinking": True,
    "plain": True,
})
with open(config_path5, "w", encoding="utf-8") as handle:
    json.dump(neg, handle, ensure_ascii=False)
result = run_agent(
    home5,
    workspace5,
    ["--no-memory", "--no-thinking", "--no-plain"],
    "/status\n/exit\n",
)
check("negative memory override", "memory: off" in result.stdout, result.stdout[-1000:])
check("negative thinking override", "thinking: off" in result.stdout, result.stdout[-1000:])
check("negative memory no enabled line", "[memory] enabled" not in result.stderr, result.stderr[-1000:])

# ---------- /config show ----------
result = run_agent(home1, workspace1, [], "/config\n/exit\n")
check("config show path", config_path1 in result.stdout, result.stdout[-800:])
check("config show defaults", '"max_model_calls": 0' in result.stdout, result.stdout[-800:])

if failures:
    print("\nFAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("\nFAILURES: none")
