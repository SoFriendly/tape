"""Opt-in, read-only project memory for a trusted Hermes profile."""

import json
import os
from pathlib import Path


def settings(user):
    profile = Path(os.environ.get("HERMES_HOME") or user / ".hermes")
    if not profile.is_absolute() or not profile.is_relative_to(user) or profile == user:
        raise ValueError("Choose a dedicated Hermes profile under your home directory")
    return profile / "config.yaml"


def edit(text, command, remove, *, paired=False):
    """Insert one YAML entry without reserializing other profile settings."""
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("Install the TAPE mcp extra for Hermes setup") from exc

    def parse(source):
        try:
            node = yaml.compose(source, Loader=yaml.SafeLoader)
            value = yaml.safe_load(source) if node else {}
        except (yaml.YAMLError, ValueError, TypeError, RecursionError):
            # YAML diagnostics may include private config lines.
            raise ValueError("Cannot parse Hermes config.yaml safely") from None
        if not isinstance(value, dict) or (node and len(node.value) != len(value)):
            raise ValueError("Expected unique Hermes profile settings")
        return node, value

    node, data = parse(text)
    servers = data.get("mcp_servers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise TypeError("Expected a Hermes mcp_servers mapping")
    if "$" in command or "\n" in command:
        raise ValueError("Unsupported interpolated Hermes launcher path")
    config = {
        "command": command,
        "args": ["serve-readonly" if paired else "serve", "hermes"],
    }
    if "tape" in servers and servers["tape"] != config:
        raise ValueError("Existing Hermes tape entry differs")
    if ("tape" in servers) != remove:
        return text

    # Flow-style JSON is valid YAML. Keep the original text around this one entry.
    line = "tape: " + json.dumps(config, ensure_ascii=False)
    if "mcp_servers" not in data:
        result = (
            text
            + ("\n" if text and not text.endswith("\n") else "")
            + "mcp_servers:\n  "
            + line
            + "\n"
        )
    else:
        section = next((v for k, v in node.value if k.value == "mcp_servers"), None)
        if section is None or (servers and len(section.value) != len(servers)):
            raise ValueError("Ambiguous Hermes mcp_servers mapping")
        if not servers:
            start, end = section.start_mark.index, section.end_mark.index
            result = (
                text[:start]
                + " "
                + json.dumps({"tape": config}, ensure_ascii=False)
                + text[end:]
            )
        elif section.flow_style:
            start, end = section.start_mark.index, section.end_mark.index
            literal = json.dumps({"tape": config}, ensure_ascii=False)
            if not remove or text[start:end] != literal:
                raise ValueError("Use a block mapping for existing Hermes servers")
            result = text[:start] + "{}" + text[end:]
        elif remove:
            key, value = next((k, v) for k, v in section.value if k.value == "tape")
            start, end = key.start_mark.index, value.end_mark.index
            if text[start:end] != line:
                raise ValueError(
                    "Hermes entry was reformatted. Remove it in Hermes settings."
                )
            result = text[:start] + ("{}" if len(servers) == 1 else "") + text[end:]
        else:
            pos = section.start_mark.index
            result = (
                text[:pos] + line + "\n" + " " * section.start_mark.column + text[pos:]
            )
    desired = dict(servers)
    if remove:
        del desired["tape"]
    else:
        desired["tape"] = config
    if parse(result)[1] != {**data, "mcp_servers": desired}:
        raise ValueError("Unexpected change to Hermes profile")
    return result
