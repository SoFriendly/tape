"""Shared local MCP client registration helpers."""

import json
import re
import shlex
import tempfile
import tomllib
from pathlib import Path

# Settings selected for the installed client versions on Studio.
CLIENTS = {
    "antigravity": (".gemini/config/mcp_config.json", "mcpServers"),
    "antigravity-ide": (".gemini/antigravity/mcp_config.json", "mcpServers"),
    "opencode": (".config/opencode/opencode.json", "mcp"),
    "codex": (".codex/config.toml", "mcp_servers"),
    "claude-code": (".claude.json", "mcpServers"),
    "claude-desktop": (
        "Library/Application Support/Claude/claude_desktop_config.json",
        "mcpServers",
    ),
    "cursor": (".cursor/mcp.json", "mcpServers"),
    "vscode": ("Library/Application Support/Code/User/mcp.json", "servers"),
    "kimi": (".kimi-code/mcp.json", "mcpServers"),
    "gemini": (".gemini/settings.json", "mcpServers"),
}


def config_path(home, name, file):
    path = home / file
    if name == "opencode" and path.with_suffix(".jsonc").exists():
        if path.exists():
            if set(json.loads(path.with_suffix(".jsonc").read_text())) <= {"$schema"}:
                return path
            raise ValueError("Ambiguous OpenCode configuration")
        # Only edit the strict JSON subset. Never strip comments.
        return path.with_suffix(".jsonc")
    return path


def entry(command, agent):
    args = ["serve", agent]
    if agent == "opencode":
        return {"type": "local", "command": [command, *args], "enabled": True}
    result = {"command": command, "args": args}
    if agent in ("claude-code", "vscode"):
        result["type"] = "stdio"
    return result


def edit(text, section, value, remove=False):
    is_toml = section == "mcp_servers"
    parse = tomllib.loads if is_toml else json.loads
    data = parse(text) if text.strip() else {}
    servers = data.get(section, {})
    if "tape" in servers and servers["tape"] != value:
        raise ValueError("Existing tape entry differs")
    if ("tape" in servers) != remove:
        return text
    if is_toml:
        snippet = "\n[mcp_servers.tape]\n" + "".join(
            f"{key} = {json.dumps(v)}\n" for key, v in value.items()
        )
        result = text.replace(snippet, "") if remove else text + snippet
    else:
        if remove:
            del servers["tape"]
            result = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        else:
            if not text.strip():
                text = "{}\n"
            if section in data:
                markers = list(re.finditer('"' + section + r'"\s*:\s*\{', text))
                decoder = json.JSONDecoder()
                markers = [
                    m
                    for m in markers
                    if decoder.raw_decode(text, m.end() - 1)[0] == servers
                ]
                if len(markers) != 1:
                    raise ValueError("Ambiguous config section")
                pos = markers[0].end()
                chunk = '"tape": ' + json.dumps(value) + ("," if servers else "")
            else:
                pos = text.index("{") + 1
                chunk = (
                    json.dumps(section)
                    + ": "
                    + json.dumps({"tape": value})
                    + ("," if data else "")
                )
            result = text[:pos] + "\n  " + chunk + "\n" + text[pos:]
            data.setdefault(section, {})["tape"] = value
    if is_toml:
        if remove:
            del servers["tape"]
            if not servers:
                data.pop(section)
        else:
            data.setdefault(section, {})["tape"] = value
    if parse(result) != data:
        raise ValueError("Unexpected config change")
    return result


def update(path, before, after):
    if before == after:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(after)
        tmp = Path(f.name)
    try:
        if path.is_symlink() or (path.read_bytes() if path.exists() else b"") != before:
            raise ValueError("Config changed while preparing")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def paired_hooks(before, run, *, remove=False, existing_only=False):
    """Keep the existing prompt hook, adding a narrow paired edit trigger."""
    obj = json.loads(before or b"{}")
    hooks = obj.setdefault("hooks", {})
    action = {
        "hooks": [
            {
                "type": "command",
                "command": shlex.join([str(run), "prompt"]),
                "timeout": 5,
            }
        ]
    }
    if existing_only and action not in hooks.get("UserPromptSubmit", []):
        return before
    for event, group in (
        ("UserPromptSubmit", action),
        ("PreToolUse", action | {"matcher": "^(Edit|apply_patch)$"}),
    ):
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise TypeError("Invalid hook settings")
        if remove:
            if group in groups:
                groups.remove(group)
            if not groups:
                del hooks[event]
        elif group not in groups:
            groups.append(group)
    if obj == json.loads(before or b"{}"):
        return before
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()
