import argparse

from config.config_loader import cfg
from core.policy import PolicyEngine, set_policy
from agent.curiosity_runtime import start_curiosity, stop_curiosity
from tools.registry import ToolRegistry
from tools.loader import load_tools
from models.llm_router import LLMRouter
from agent.agent_loop import AgentLoop
from interface.cli_interface import CLIInterface


def main():
    parser = argparse.ArgumentParser(description="Arbiter CLI")
    parser.add_argument("--dry-run", action="store_true",
                        help="preview every action without executing anything")
    parser.add_argument("--readonly", action="store_true",
                        help="permit only read-only and network tools")
    parser.add_argument("--guarded", action="store_true",
                        help="refuse any change that cannot be undone")
    parser.add_argument("--curiosity", action="store_true",
                        help="research topics on your own time while the machine is idle")
    args = parser.parse_args()

    mode = ("dry_run" if args.dry_run else
            "readonly" if args.readonly else
            "guarded" if args.guarded else None)
    if mode:
        set_policy(PolicyEngine(mode=mode))
        print(f"  [policy mode: {mode}]")

    # 1. Tool system
    registry = ToolRegistry()
    load_tools(registry)

    # 2. LLM — registry passed so generate_action can build tool prompts
    llm = LLMRouter(registry)

    # 3. Agent
    agent = AgentLoop(llm, registry)

    # 4. Background research (off unless enabled)
    scheduler = start_curiosity(agent, force=args.curiosity)

    # 5. CLI
    cli = CLIInterface(agent)
    try:
        cli.start()
    finally:
        stop_curiosity(scheduler)


if __name__ == "__main__":
    main()
