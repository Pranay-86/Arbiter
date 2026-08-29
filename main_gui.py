"""
Arbiter -- GUI entry point.

Launches the web interface (a local, Claude-style chat UI) instead of the
old PyQt6 desktop window, which is now legacy (interface/gui_interface.py).

    python main_gui.py                # starts server + opens your browser
    python main_gui.py --no-browser   # just starts the server
    python main_gui.py --port 9000    # custom port

No extra dependencies required -- the web interface is stdlib-only.
"""

import argparse

from config.config_loader import cfg
from core.policy import PolicyEngine, set_policy
from tools.registry import ToolRegistry
from tools.loader import load_tools
from models.llm_router import LLMRouter
from agent.agent_loop import AgentLoop
from interface.web_server import launch_web
from agent.curiosity_runtime import start_curiosity, stop_curiosity


def main():
    parser = argparse.ArgumentParser(description="Arbiter web interface")
    parser.add_argument("--host", default=cfg.get("web.host", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=cfg.get("web.port", 8321))
    parser.add_argument("--no-browser", action="store_true",
                        help="don't auto-open the browser")
    parser.add_argument("--dry-run", action="store_true",
                        help="preview every action without executing anything")
    parser.add_argument("--readonly", action="store_true",
                        help="permit only read-only and network tools")
    parser.add_argument("--guarded", action="store_true",
                        help="refuse any change that cannot be undone")
    parser.add_argument("--auth", action="store_true",
                        help="require an access token (automatic when not on loopback)")
    parser.add_argument("--curiosity", action="store_true",
                        help="research topics on your own time while the machine is idle")
    args = parser.parse_args()

    mode = ("dry_run" if args.dry_run else
            "readonly" if args.readonly else
            "guarded" if args.guarded else None)
    if mode:
        set_policy(PolicyEngine(mode=mode))
        print(f"  [policy mode: {mode}]")

    registry = ToolRegistry()
    load_tools(registry)
    llm   = LLMRouter(registry)
    agent = AgentLoop(llm, registry)

    scheduler = start_curiosity(agent, force=args.curiosity)

    try:
        launch_web(agent, host=args.host, port=args.port,
                   open_browser=not args.no_browser,
                   auth=True if args.auth else None)
    finally:
        stop_curiosity(scheduler)


if __name__ == "__main__":
    main()
