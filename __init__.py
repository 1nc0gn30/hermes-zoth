"""Zoth plugin for Hermes: Zoth Studio tool catalog + ZOTHOS local services."""

from pathlib import Path

from . import schemas, tools

__version__ = tools.PLUGIN_VERSION


def register(ctx):
    tools.bind_context(ctx)
    if hasattr(ctx, "on_unload"):
        ctx.on_unload(lambda: tools.bind_context(None))

    ctx.register_tool(name="zoth_studio_search", toolset="zoth", schema=schemas.STUDIO_SEARCH, handler=tools.studio_search)
    ctx.register_tool(name="zoth_studio_tool", toolset="zoth", schema=schemas.STUDIO_TOOL, handler=tools.studio_tool)
    ctx.register_tool(name="zoth_status", toolset="zoth", schema=schemas.STATUS, handler=tools.status)
    ctx.register_tool(name="zoth_pull_tool", toolset="zoth", schema=schemas.PULL_TOOL, handler=tools.pull_tool)
    ctx.register_tool(name="zoth_bridge_post", toolset="zoth", schema=schemas.BRIDGE_POST, handler=tools.bridge_post)
    ctx.register_tool(name="zoth_ecosystem_targets", toolset="zoth", schema=schemas.ECOSYSTEM_TARGETS, handler=tools.ecosystem_targets)
    ctx.register_tool(name="zoth_growth_directories", toolset="zoth", schema=schemas.GROWTH_DIRECTORIES, handler=tools.growth_directories)

    if hasattr(ctx, "register_command"):
        ctx.register_command(
            name="zoth",
            handler=tools.slash_command,
            description="Search Zoth Studio tools, run read-only diagnostics, probe local ZOTHOS services, or inspect ecosystem targets",
            args_hint="[status | doctor | search <query> | tool <id> | ecosystem | growth | help]",
        )

    skills = Path(__file__).parent / "skills"
    if skills.is_dir():
        for child in sorted(skills.iterdir()):
            if (child / "SKILL.md").exists():
                ctx.register_skill(child.name, child / "SKILL.md")
