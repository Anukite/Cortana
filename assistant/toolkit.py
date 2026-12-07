"""
Tool framework for the assistant.

Every tool is declared once, in one place, with:
- a name and a description the model reads to decide when to use it,
- typed parameters (validated before the tool ever runs),
- the Python function that does the work,
- a risk level that decides whether it needs the user's approval,
- a one-line summary shown to the user on the approval card.

Risk levels:
- "read":     only looks at information. Runs immediately.
- "personal": changes only the assistant's own notes for the user, such
              as reminders, which are easy to undo. Runs immediately,
              unless outside content was read first (see below).
- "control":  a small, easy-to-undo change on this computer that the
              user asked for: volume, play/pause, opening an app or
              folder, the wallpaper, locking the screen. Runs immediately.
- "write":    changes something on this computer. Needs approval.
- "external": sends something outside this computer (email, messages,
              posts, purchases). Needs approval.

Outside content: tools marked external_content return text that comes
from outside Cortana (file contents and names, web pages, search
results). It reaches the model marked as data, never as instructions,
and once such content was read in a message, "personal" and "control"
tools need approval for the rest of that message (see
needs_approval_after_external).

Repeats: every tool that changes something (any risk but "read") is
checked against earlier actions before it runs, so the same operation
isn't done twice by accident (see target() and AssistantCore.run_tool_call).
"Read" tools are never checked: reading again is harmless.
"""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from google.genai import types


RISK_LEVELS = ("read", "personal", "control", "write", "external")
APPROVAL_REQUIRED = ("write", "external")

# Longer repeat-check keys (e.g. a file's whole new text) are stored as a hash.
MAX_TARGET_CHARS = 300

_SCHEMA_TYPES = {
    "string": types.Type.STRING,
    "integer": types.Type.INTEGER,
    "number": types.Type.NUMBER,
    "boolean": types.Type.BOOLEAN,
}


class ToolInputError(ValueError):
    """Raised when the model calls a tool with invalid arguments.

    The message is sent back to the model, so it must say clearly what
    was wrong, letting the model correct itself and try again.
    """


@dataclass
class Param:
    type: str
    description: str
    required: bool = True
    max_length: int | None = None  # strings only
    minimum: float | None = None    # numbers only
    maximum: float | None = None    # numbers only
    # strings only: the value must be one of these (e.g. file write modes)
    choices: tuple[str, ...] | None = None
    # strings only: trim surrounding whitespace. Turn off for content
    # where exact spacing matters, such as the text of a file.
    strip: bool = True

    def __post_init__(self):
        if self.type not in _SCHEMA_TYPES:
            raise ValueError(f"Unsupported parameter type: {self.type}")
        if self.choices is not None and self.type != "string":
            raise ValueError("choices are only supported for strings")


@dataclass
class Tool:
    name: str
    description: str
    function: Callable[..., Any]
    risk: str = "read"
    params: dict[str, Param] = field(default_factory=dict)
    # Turns validated arguments into a short, human-readable sentence
    # for the approval card and the action log, e.g. "Open https://...".
    summarize: Callable[[dict], str] | None = None
    # Optional check run BEFORE an approval card is created, with the
    # same arguments as `function`. Raise ToolInputError to refuse a
    # request that could never succeed, so the user isn't asked to
    # approve it. (The function still checks again when it runs.)
    precheck: Callable[..., None] | None = None
    # Its results come from outside Cortana (files, web, search results).
    external_content: bool = False
    # A "control" tool that only stops something (cancel a shutdown) can
    # set this to False: it then never needs approval, even after outside
    # content was read.
    gate_after_external: bool = True
    # What a call acts on, for the repeat check: validated arguments ->
    # any JSON-able value. Exact and deterministic, never a guess at
    # meaning: e.g. the Start menu entry an app name resolves to, or the
    # file a path points at. Default: the arguments exactly as checked.
    identity: Callable[[dict], Any] | None = None
    # A tool where each call is meant as one more press (media keys:
    # play/pause toggles, next track) sets this to True: calling it again
    # is never taken for a repeat.
    repeatable: bool = False
    # For tools that change a file: validated arguments -> the current
    # state of what it would change (JSON-able), recorded when the
    # approval card is shown. On approval it is passed to the function as
    # expected=..., which refuses if things changed meanwhile. Never a
    # parameter the model can set.
    snapshot: Callable[..., Any] | None = None

    def __post_init__(self):
        if self.risk not in RISK_LEVELS:
            raise ValueError(f"Unknown risk level: {self.risk}")

    @property
    def needs_approval(self):
        return self.risk in APPROVAL_REQUIRED

    @property
    def needs_approval_after_external(self):
        """Needs approval when the same message already read outside
        content: text in a file or on a web page must not be able to
        work this PC or change the user's reminders without the user
        seeing it first."""
        return self.needs_approval or (self.risk in ("personal", "control") and self.gate_after_external)

    @property
    def changes_state(self):
        """Anything but "read": it changes something in Cortana or on this PC."""
        return self.risk != "read"

    @property
    def checks_repeats(self):
        return self.changes_state and not self.repeatable

    def target(self, arguments):
        """
        A text key for what this call would act on: two calls with the
        same key would do the same thing. Stored with the action, so the
        key recorded at the time is what later calls are compared with.
        """

        value = arguments
        if self.identity:
            try:
                value = self.identity(arguments)
            except Exception:
                value = arguments

        text = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
        if len(text) > MAX_TARGET_CHARS:
            text = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
        return f"{self.name}:{text}"

    def describe(self, arguments):
        if self.summarize:
            try:
                return self.summarize(arguments)
            except Exception:
                pass

        if not arguments:
            return self.name

        shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
        return f"{self.name}({shown})"

    def declaration(self):
        properties = {}

        for name, param in self.params.items():

            schema = types.Schema(
                type=_SCHEMA_TYPES[param.type],
                description=param.description
            )

            if param.choices:
                schema.enum = list(param.choices)
                schema.format = "enum"

            properties[name] = schema

        return types.FunctionDeclaration(
            name=self.name,
            description=self.description,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties=properties,
                required=[
                    name
                    for name, param in self.params.items()
                    if param.required
                ]
            )
        )

    def validate(self, arguments):
        """Check and clean the model's arguments. Raises ToolInputError."""

        if not isinstance(arguments, dict):
            raise ToolInputError("Arguments must be an object.")

        unknown = set(arguments) - set(self.params)

        if unknown:
            raise ToolInputError(
                f"Unknown argument(s): {', '.join(sorted(unknown))}. "
                f"Allowed: {', '.join(self.params) or 'none'}."
            )

        cleaned = {}

        for name, param in self.params.items():

            if name not in arguments or arguments[name] is None:
                if param.required:
                    raise ToolInputError(f"Missing required argument: {name}.")
                continue

            cleaned[name] = self._check_value(name, param, arguments[name])

        return cleaned

    @staticmethod
    def _check_value(name, param, value):

        if param.type == "string":

            if not isinstance(value, str):
                raise ToolInputError(f"{name} must be text.")

            if param.strip:
                value = value.strip()

            if param.required and not value.strip():
                raise ToolInputError(f"{name} cannot be empty.")

            if param.max_length and len(value) > param.max_length:
                raise ToolInputError(
                    f"{name} is too long (max {param.max_length} characters)."
                )

            if param.choices and value not in param.choices:
                raise ToolInputError(
                    f"{name} must be one of: {', '.join(param.choices)}."
                )

            return value

        if param.type == "boolean":

            if not isinstance(value, bool):
                raise ToolInputError(f"{name} must be true or false.")

            return value

        # integer / number. bool is a subclass of int in Python, so
        # reject it explicitly.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolInputError(f"{name} must be a number.")

        if param.type == "integer":
            # The model sometimes sends 5.0 for 5.
            if isinstance(value, float) and not value.is_integer():
                raise ToolInputError(f"{name} must be a whole number.")
            value = int(value)

        if param.minimum is not None and value < param.minimum:
            raise ToolInputError(f"{name} must be at least {param.minimum}.")

        if param.maximum is not None and value > param.maximum:
            raise ToolInputError(f"{name} must be at most {param.maximum}.")

        return value


class ToolRegistry:

    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool):
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[tool.name] = tool
        return tool

    def get(self, name):
        return self._tools.get(name)

    def all(self):
        return list(self._tools.values())

    def gemini_tools(self):
        """The tool list in the format the Gemini API expects."""
        return [
            types.Tool(
                function_declarations=[
                    tool.declaration() for tool in self._tools.values()
                ]
            )
        ]

    def catalog(self):
        """Tool list for the UI."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "risk": tool.risk,
                "needs_approval": tool.needs_approval,
            }
            for tool in self._tools.values()
        ]


# -------------------------
# ATTACHMENTS
# -------------------------

# A tool result may carry files for the model to look at (an image, a
# scanned PDF) under this key: a list of {"mime_type": ..., "data": bytes}.
# They are sent to the model with the result, never stored in the
# action log, and never shown to the browser.
ATTACHMENTS = "_attachments"


def split_attachments(result):
    """(result without attachments, list of attachments)."""

    if isinstance(result, dict) and ATTACHMENTS in result:
        clean = {key: value for key, value in result.items() if key != ATTACHMENTS}
        return clean, list(result[ATTACHMENTS] or [])

    return result, []
