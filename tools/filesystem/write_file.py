import re
from pathlib import Path
from tools.tool_base import Tool
from core.logger import get_logger

logger = get_logger("write_file")

# Extension -> markdown fence language tokens the LLM tends to prepend.
# Seen in live logs (2026-07-11): bfs.py was written with a literal
# "python\n" first line because the model carried the code-fence language
# into the JSON content value.
_LANG_TOKENS = {
    ".py":   {"python", "py"},
    ".c":    {"c"},
    ".h":    {"c"},
    ".cpp":  {"cpp", "c++"},
    ".js":   {"javascript", "js"},
    ".java": {"java"},
    ".html": {"html"},
    ".css":  {"css"},
    ".json": {"json"},
    ".sql":  {"sql"},
    ".sh":   {"bash", "sh", "shell"},
    ".ps1":  {"powershell"},
}


def _strip_markdown_artifacts(path: Path, content: str) -> str:
    """
    Remove markdown code-fence artifacts the LLM sometimes leaves in file
    content: surrounding ``` fences (with or without a language tag), or a
    bare first line that is exactly the fence-language token for the file's
    extension. Conservative on purpose — plain prose files are untouched.
    """
    text = content
    stripped = text.strip()

    # Whole content wrapped in a fenced block
    if stripped.startswith("```"):
        lines = stripped.split("\n")
        if len(lines) >= 2 and lines[-1].strip() == "```":
            lines = lines[1:-1]          # drop opening fence (incl. lang) + closing
            text = "\n".join(lines)
            logger.info("write_file: stripped surrounding markdown fences")
            return text

    # Bare language token as the first line of a code file
    tokens = _LANG_TOKENS.get(path.suffix.lower())
    if tokens:
        first, _, rest = text.lstrip("\n").partition("\n")
        if first.strip().lower() in tokens and rest:
            logger.info("write_file: stripped leading '%s' language line", first.strip())
            return rest

    return content


_ESCAPE_ONLY_RE = re.compile(r"\\[nrt]")


def _repair_literal_escapes(content: str) -> str:
    """
    Convert literal backslash-n / -t / -r sequences into real whitespace when
    the content plainly has none of its own.

    A model that double-escapes its JSON produces a "file" that is a single
    physical line containing the characters \\n between statements. For a
    Python script that means the whole program is one comment: it runs,
    exits 0, and prints nothing -- which is exactly what the 2026-08-03 eval
    saw as "Executed (no output)" on B1, and what left a malformed bfs.py in
    the project root back in July.

    Deliberately narrow: only fires when the content contains NO real
    newline at all but does contain literal escape sequences. Prose that
    happens to mention \\n is untouched because such a file would still have
    real line breaks of its own.
    """
    if "\n" in content or not _ESCAPE_ONLY_RE.search(content):
        return content
    repaired = (content.replace("\\r\\n", "\n")
                       .replace("\\n", "\n")
                       .replace("\\t", "\t")
                       .replace("\\r", "\n"))
    logger.info("write_file: repaired %d literal escape sequence(s) -- content "
                "had no real newlines", len(_ESCAPE_ONLY_RE.findall(content)))
    return repaired


class WriteFileTool(Tool):

    name = "write_file"
    description = (
        "Write text content to a local file. "
        "Creates parent directories if they do not exist."
    )
    parameters = {
        "path":    "string — full path to the file",
        "content": "string — text content to write"
    }

    def execute(self, path: str, content: str) -> dict:
        p = Path(path).expanduser()
        try:
            content = _strip_markdown_artifacts(p, content)
            content = _repair_literal_escapes(content)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            logger.info("write_file: wrote %d bytes to %s", len(content), p)
            return {"status": "written", "path": str(p), "bytes": len(content)}
        except PermissionError:
            return {"error": f"Permission denied writing to '{p}'"}
        except Exception as exc:
            return {"error": str(exc)}
