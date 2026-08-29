from abc import ABC, abstractmethod


class Tool(ABC):
    """
    Abstract base class for all Arbiter tools.

    Subclasses must set:
        name        : str   — unique identifier used in action JSON
        description : str   — plain-English description for LLM prompts
        parameters  : dict  — {param_name: type_description}

    And implement:
        execute(**kwargs) -> any
    """

    name: str = ""
    description: str = ""
    parameters: dict = {}

    @abstractmethod
    def execute(self, **kwargs):
        raise NotImplementedError

    def __repr__(self):
        return f"<Tool name={self.name!r}>"
