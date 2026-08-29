import pkgutil
import importlib
import inspect

import tools
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("tool_loader")


def load_tools(registry):
    """
    Auto-discovers and registers all Tool subclasses in the tools package.
    No tool names are hardcoded — any new tool file is picked up automatically.
    """
    for finder, module_name, ispkg in pkgutil.walk_packages(
        tools.__path__, tools.__name__ + "."
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:
            logger.warning("Could not import %s: %s", module_name, exc)
            continue

        for name, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, Tool) and obj is not Tool and obj.__module__ == module.__name__:
                try:
                    instance = obj()
                    registry.register(instance)
                    logger.debug("Registered tool: %s", instance.name)
                except Exception as exc:
                    logger.warning("Could not register %s: %s", name, exc)
