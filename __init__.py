"""Hermes entry point. Importing the plugin does not start a monitor."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .guard import Guard
from .settings import Settings

if TYPE_CHECKING:
    from hermes_cli.plugins import PluginContext

LOG = logging.getLogger("vram-guard")
USAGE = "Usage: /vram-guard status | on | off | doctor | add <process>"


def register(ctx: PluginContext) -> None:
    try:
        settings = Settings.load(ctx.get_config)
    except Exception as error:
        # A read failure must not arm the guard or expose raw settings in logs.
        LOG.error("VRAM Guard: invalid configuration (%s); disabled", type(error).__name__)
        guard = None
    else:
        guard = Guard(settings)

    def command(raw_args: str = "", *, platform: str = "") -> str:
        if platform not in ("cli", "tui", "desktop", "local"):
            return "VRAM Guard commands require a trusted local Hermes session."
        if guard is None:
            return "VRAM Guard OFF: invalid configuration. Check plugin settings and reload."
        if not isinstance(raw_args, str) or len(raw_args) > 160 or (raw_args and not raw_args.isprintable()):
            return USAGE
        verb, _, name = raw_args.strip().partition(" ")
        verb, name = verb.lower(), name.strip()
        if verb == "add" and name:
            try:
                if guard.add(name):
                    return f"Added {name} until plugin reload."
                return "Process already watched."
            except ValueError:
                return USAGE + " (one valid basename; maximum 128 entries)"
        if name:
            return USAGE
        if verb in ("on", "off"):
            try:
                guard.set_enabled(verb == "on")
            except RuntimeError:
                guard.set_enabled(False)
                LOG.error("VRAM Guard: monitor could not start")
                return "VRAM Guard OFF: monitor could not start."
            return guard.status()
        if verb in ("", "status"):
            return guard.status()
        if verb == "doctor":
            return guard.doctor()
        return USAGE

    registration = ctx.register_command(
        "vram-guard", handler=command, description="Manage local llama.cpp VRAM protection",
        args_hint="status | on | off | doctor | add <process>", argument_mode="text",
    )
    if guard is None:
        return
    if registration is None:
        raise RuntimeError("vram-guard command registration refused")
    handles = (
        ctx.register_hook("pre_api_request", guard.begin),
        ctx.register_hook("post_api_request", guard.end),
        ctx.register_hook("api_request_error", guard.end),
        ctx.register_hook("pre_auxiliary_call", guard.begin),
        ctx.register_hook("post_auxiliary_call", guard.end),
    )
    if any(handle is None for handle in handles):
        raise RuntimeError("vram-guard generation observer registration refused")
    # Hermes tears registrations down in reverse order. Stop first, while all
    # request observers are still installed.
    ctx.on_unload(guard.close)
    guard.start()
