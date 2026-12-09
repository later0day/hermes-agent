"""Turn-scoped status-card coordinator for gateway platforms.

This is presentation-only state. It consumes agent callback events, keeps a
compact per-turn view of assistant progress + tool lifecycle, and updates one
editable platform message/card. It does not mutate agent history, prompts, or
tool schemas.
"""

from __future__ import annotations

import inspect
import logging
import queue
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from agent.i18n import t

logger = logging.getLogger("gateway.turn_status_card")

_DONE = object()


# -----------------------------------------------------------------
# Per-tool emoji subclassification — picks a more specific glyph
# for high-volume tools so a row of N terminal calls or N file
# reads isn't a wall of the same icon.
#
# Resolution order in ``_resolve_tool_emoji`` is:
#   1. Skin override on the tool name (highest priority — user
#      preference wins).
#   2. Subclassified emoji for ``terminal`` / ``read_file`` based on
#      the call's preview text.
#   3. Tool-registry default emoji.
#   4. ⚡ fallback.
# Only ``terminal`` and ``read_file`` get subclassified today; both
# fire dozens of times per turn for typical sessions and benefit
# the most from a richer vocabulary.
# -----------------------------------------------------------------

_TERMINAL_COMMAND_EMOJI: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*git(\s|$)"), "🌳"),
    (re.compile(r"^\s*(pytest|unittest|jest|vitest|mocha|cargo\s+test|go\s+test|mvn\s+test|npm\s+test|pnpm\s+test|yarn\s+test)\b"), "🧪"),
    (re.compile(r"^\s*(pip|pip3|uv|pnpm|yarn|npm|cargo|brew|apt|apt-get)\s+(install|add|i|sync|update|upgrade)\b"), "📦"),
    (re.compile(r"^\s*(docker|docker-compose|podman|kubectl|helm|nerdctl)\b"), "🐳"),
    (re.compile(r"^\s*(curl|wget|http|httpie)\b"), "🌐"),
    (re.compile(r"^\s*(ls|find|tree|fd|locate)\b"), "🗂️"),
    (re.compile(r"^\s*(cat|head|tail|less|more|bat)\b"), "👀"),
    (re.compile(r"^\s*(grep|rg|ripgrep|ag|ack)\b"), "🔍"),
    (re.compile(r"^\s*(rm|mv|cp|chmod|chown|mkdir|touch|ln)\b"), "🧹"),
    (re.compile(r"^\s*(ps|kill|top|htop|lsof|netstat|ss|jobs|launchctl|systemctl)\b"), "🔧"),
    (re.compile(r"^\s*(python|python3|node|deno|ruby|bash|sh|zsh|fish|tsx|ts-node)\b"), "▶️"),
    (re.compile(r"^\s*(make|cmake|gradle|mvn|bazel|just)\b"), "🔨"),
    (re.compile(r"^\s*(echo|printf|pwd|whoami|date|env|export|source)\b"), "🪶"),
]

_READ_FILE_EXT_EMOJI: dict[str, str] = {
    # Python
    ".py": "🐍",
    ".pyi": "🐍",
    # TypeScript — brand blue
    ".ts": "🔷",
    ".tsx": "🔷",
    # JavaScript — brand yellow
    ".js": "🟡",
    ".jsx": "🟡",
    ".mjs": "🟡",
    ".cjs": "🟡",
    # Docs / prose
    ".md": "📝",
    ".rst": "📝",
    ".txt": "📝",
    # Config / data
    ".yaml": "⚙️",
    ".yml": "⚙️",
    ".toml": "⚙️",
    ".ini": "⚙️",
    ".cfg": "⚙️",
    ".conf": "⚙️",
    ".json": "🗂️",
    ".xml": "🏷️",
    ".csv": "📊",
    # Web
    ".html": "🌐",
    ".htm": "🌐",
    ".css": "🎨",
    ".scss": "🎨",
    ".sass": "🎨",
    ".less": "🎨",
    # Frameworks
    ".vue": "💚",
    ".svelte": "🔥",
    # Systems / compiled
    ".go": "🐹",
    ".rs": "🦀",
    ".c": "⚙️",
    ".h": "⚙️",
    ".cpp": "⚙️",
    ".cc": "⚙️",
    ".cxx": "⚙️",
    ".hpp": "⚙️",
    ".zig": "⚡",
    ".wasm": "🧩",
    # JVM
    ".java": "☕",
    ".kt": "🟣",
    ".kts": "🟣",
    ".scala": "🔴",
    ".sc": "🔴",
    ".clj": "🔵",
    ".cljs": "🔵",
    # .NET
    ".cs": "🎵",
    ".fs": "🎵",
    ".fsi": "🎵",
    ".vb": "🎵",
    # Ruby
    ".rb": "💎",
    ".erb": "💎",
    # Shell — shell = 贝壳
    ".sh": "🐚",
    ".bash": "🐚",
    ".zsh": "🐚",
    ".fish": "🐚",
    # Apple
    ".swift": "🐦",
    ".m": "🍎",
    ".mm": "🍎",
    # Web / mobile scripting
    ".php": "🐘",
    ".dart": "🎯",
    ".lua": "🌙",
    # Functional
    ".ex": "⚗️",
    ".exs": "⚗️",
    ".erl": "📡",
    ".hrl": "📡",
    ".hs": "λ",
    ".lhs": "λ",
    ".ml": "🐫",
    ".mli": "🐫",
    ".pl": "🐪",
    ".pm": "🐪",
    ".jl": "💜",
    # Data / analytics
    ".r": "📈",
    ".R": "📈",
    ".ipynb": "🪐",
    ".sql": "🗃️",
    # Infra / cloud
    ".tf": "🌍",
    ".tfvars": "🌍",
    ".nix": "❄️",
    ".proto": "📡",
    ".graphql": "🔮",
    ".gql": "🔮",
    # Web3
    ".sol": "💎",
    # Meta
    ".log": "📋",
    ".lock": "🔒",
    ".env": "🔑",
    ".pem": "🔑",
    ".key": "🔑",
    ".cert": "🔐",
    ".crt": "🔐",
}

_READ_FILE_BASENAME_EMOJI: dict[str, str] = {
    # Containers
    "dockerfile": "🐳",
    "docker-compose.yml": "🐳",
    "docker-compose.yaml": "🐳",
    ".dockerignore": "🐳",
    # Build
    "makefile": "🔨",
    "cmakelists.txt": "🔨",
    "build.gradle": "🐘",
    "build.gradle.kts": "🟣",
    "pom.xml": "☕",
    # Ruby
    "rakefile": "💎",
    "gemfile": "💎",
    "gemfile.lock": "🔒",
    # Python ecosystem
    "pipfile": "🐍",
    "pipfile.lock": "🔒",
    "pyproject.toml": "🐍",
    "setup.py": "🐍",
    "setup.cfg": "🐍",
    "requirements.txt": "🐍",
    # Node ecosystem
    "package.json": "📦",
    "package-lock.json": "🔒",
    "yarn.lock": "🔒",
    "pnpm-lock.yaml": "🔒",
    "tsconfig.json": "🔷",
    "vite.config.ts": "⚡",
    "vite.config.js": "⚡",
    "webpack.config.js": "📦",
    "jest.config.js": "🧪",
    "jest.config.ts": "🧪",
    ".eslintrc": "🔍",
    ".eslintrc.json": "🔍",
    ".prettierrc": "🎨",
    # Go ecosystem
    "go.mod": "🐹",
    "go.sum": "🐹",
    # Rust ecosystem
    "cargo.toml": "🦀",
    "cargo.lock": "🔒",
    # Git
    ".gitignore": "🌳",
    ".gitattributes": "🌳",
    ".gitmodules": "🌳",
    # Env / secrets
    ".env": "🔑",
    ".env.local": "🔑",
    ".env.example": "🔑",
    # Docs
    "readme": "📖",
    "readme.md": "📖",
    "license": "⚖️",
    "license.md": "⚖️",
    "changelog": "📝",
    "changelog.md": "📝",
    # System
    "procfile": "📜",
    "vagrantfile": "📜",
}


def _terminal_emoji_for_command(preview: str) -> str:
    """Pick a command-aware emoji for a ``terminal`` call.

    Falls back to 💻 for commands not in the table. The table covers
    the patterns we see most often in real sessions (git, package
    managers, test runners, containers, file utilities) so a row of
    mixed commands becomes visually distinguishable at a glance.
    """
    if not preview:
        return "💻"
    for pattern, emoji in _TERMINAL_COMMAND_EMOJI:
        if pattern.match(preview):
            return emoji
    return "💻"


def _read_file_emoji_for_path(preview: str) -> str:
    """Pick an extension/basename-aware emoji for a ``read_file`` call."""
    if not preview:
        return "📖"
    path = preview.strip().strip('"').strip("'")
    base = path.rsplit("/", 1)[-1].lower()
    special = _READ_FILE_BASENAME_EMOJI.get(base)
    if special:
        return special
    if "." not in base:
        return "📖"
    ext = "." + base.rsplit(".", 1)[-1]
    return _READ_FILE_EXT_EMOJI.get(ext, "📖")


@dataclass
class ToolStatusEntry:
    key: str
    name: str
    preview: str = ""
    status: str = "running"
    duration: Optional[float] = None
    is_error: bool = False
    started_at: float = 0.0
    # Compact error summary (≤100 chars) extracted from the tool
    # result. Only populated when ``is_error=True``. Rendered after the
    # preview on failure lines so the user does not need to dig through
    # logs to see what went wrong.
    error_summary: str = ""


@dataclass
class TurnStatusCardConfig:
    edit_interval: float = 0.5
    preview_max_len: int = 40
    assistant_preview_max_len: int = 900
    max_tools: int = 6
    verbose: bool = False
    # Activate the status card after this many streaming-delta characters
    # accumulate, even if no tool / commentary / reasoning event has
    # arrived yet. Keeps short answers card-free while still giving long
    # streaming-only answers a "working on it" indicator. Set to 0 to
    # disable delta-driven activation entirely.
    delta_activation_threshold: int = 200
    # Max characters of the tool error summary appended to failed
    # tool lines. Keeps the card compact while still telling the
    # user "what went wrong" without forcing a log dive.
    error_summary_max_len: int = 100


class TurnStatusCardCoordinator:
    """Maintain and update one live status card for an agent turn."""

    _MEDIA_RE = re.compile(r"(?:\[\[audio_as_voice\]\]\s*)?MEDIA:\S+")

    # Braille rotation keeps a constant visual width and avoids a grow-then-reset jump.
    _SPINNER: list[str] = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

    def __init__(
        self,
        *,
        adapter: Any,
        chat_id: str,
        metadata: Optional[dict[str, Any]] = None,
        config: Optional[TurnStatusCardConfig] = None,
    ) -> None:
        self.adapter = adapter
        self.chat_id = chat_id
        self.metadata = dict(metadata or {})
        self.config = config or TurnStatusCardConfig()
        self._queue: queue.Queue[Any] = queue.Queue()
        self._tools: dict[str, ToolStatusEntry] = {}
        self._tool_order: list[str] = []
        self._assistant_text = ""
        self._commentary = ""
        self._message_id: Optional[str] = None
        self._active = False
        self._dirty = False
        self._finished = False
        self._disabled = False
        self._last_flush = 0.0
        self._fallback_counter = 0
        self._edit_accepts_metadata: Optional[bool] = None
        # Animation frame counter — incremented on every _render(), wraps at 12
        self._frame: int = 0
        # True when the only activation signal so far has been streaming
        # deltas. Used to avoid echoing the answer text into the status
        # card while the final-answer card has not yet been delivered.
        # Reverts to False as soon as a tool / commentary / reasoning
        # event arrives.
        self._streaming_only_activation = False

    @property
    def message_id(self) -> Optional[str]:
        return self._message_id

    @property
    def active(self) -> bool:
        return self._active

    def set_verbose(self, verbose: bool) -> None:
        self.config.verbose = bool(verbose)
        if self._active:
            self._dirty = True

    def on_delta(self, text: Optional[str]) -> None:
        if text is None:
            self._queue.put(("segment",))
            return
        if text:
            self._queue.put(("delta", str(text)))

    def on_commentary(self, text: str) -> None:
        if text:
            self._queue.put(("commentary", str(text)))

    def on_tool_progress(
        self,
        event_type: str,
        tool_name: Optional[str] = None,
        preview: Optional[str] = None,
        args: Optional[dict] = None,
        **kwargs: Any,
    ) -> None:
        self._queue.put((
            "tool",
            event_type,
            tool_name,
            preview,
            args,
            dict(kwargs),
        ))

    def finish(self) -> None:
        if self._finished:
            return
        self._queue.put(_DONE)

    async def run(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                if self._should_flush():
                    await self._flush(finalize=False)
                await self._sleep()
                continue

            if item is _DONE:
                self._finished = True
                self._drain_pending()
                if self._active:
                    await self._flush(finalize=True, force=True)
                return

            self._apply(item)
            if self._should_flush(immediate=self._message_id is None):
                await self._flush(finalize=False)

    async def _sleep(self) -> None:
        import asyncio

        await asyncio.sleep(0.1)

    def _drain_pending(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                return
            if item is _DONE:
                continue
            self._apply(item)

    def _apply(self, item: Any) -> None:
        if self._disabled:
            return
        kind = item[0] if isinstance(item, tuple) and item else None
        if kind == "delta":
            self._assistant_text += item[1]
            # Delta-driven activation: long streaming-only answers get a
            # "working on it" status card so the user is not staring at
            # silence between submit and the final-answer card.
            threshold = int(self.config.delta_activation_threshold or 0)
            if (
                not self._active
                and threshold > 0
                and len(self._assistant_text) >= threshold
            ):
                self._active = True
                self._streaming_only_activation = True
            if self._active:
                self._dirty = True
            return
        if kind == "commentary":
            self._commentary = item[1]
            self._active = True
            self._streaming_only_activation = False
            self._dirty = True
            return
        if kind == "segment":
            if self._active:
                self._dirty = True
            return
        if kind == "tool":
            _, event_type, tool_name, preview, args, kwargs = item
            self._apply_tool_event(event_type, tool_name, preview, args, kwargs)

    def _apply_tool_event(
        self,
        event_type: str,
        tool_name: Optional[str],
        preview: Optional[str],
        args: Optional[dict],
        kwargs: dict[str, Any],
    ) -> None:
        if event_type == "tool.started":
            if not tool_name:
                return
            key = self._tool_key(tool_name, kwargs)
            entry = self._tools.get(key)
            if entry is None:
                entry = ToolStatusEntry(
                    key=key,
                    name=str(tool_name),
                    started_at=time.monotonic(),
                )
                self._tools[key] = entry
                self._tool_order.append(key)
            entry.preview = self._preview_text(preview, args)
            entry.status = "running"
            entry.is_error = False
            entry.duration = None
            self._active = True
            self._streaming_only_activation = False
            self._dirty = True
            return

        if event_type == "tool.completed":
            if not tool_name:
                return
            key = self._find_tool_key(tool_name, kwargs)
            if key is None:
                key = self._tool_key(tool_name, kwargs)
                self._tools[key] = ToolStatusEntry(
                    key=key,
                    name=str(tool_name),
                    started_at=time.monotonic(),
                )
                self._tool_order.append(key)
            entry = self._tools[key]
            entry.status = "failed" if bool(kwargs.get("is_error")) else "completed"
            entry.is_error = bool(kwargs.get("is_error"))
            duration = kwargs.get("duration")
            if isinstance(duration, (int, float)):
                entry.duration = float(duration)
            if entry.is_error:
                entry.error_summary = self._extract_error_summary(
                    kwargs.get("result"),
                )
            self._active = True
            self._streaming_only_activation = False
            self._dirty = True
            return

        if event_type in {"_thinking", "reasoning.available"}:
            text = preview or tool_name or ""
            if text:
                self._commentary = str(text)
                self._active = True
                self._streaming_only_activation = False
                self._dirty = True

    def _tool_key(self, tool_name: str, kwargs: dict[str, Any]) -> str:
        key = self._identity_tool_key(kwargs)
        if key is not None:
            return key
        self._fallback_counter += 1
        return f"fallback:{self._fallback_counter}:{tool_name}"

    def _identity_tool_key(self, kwargs: dict[str, Any]) -> Optional[str]:
        scope = kwargs.get("subagent_id") or kwargs.get("child_session_id") or ""
        scope_prefix = f"{scope}:" if scope else ""
        call_id = kwargs.get("tool_call_id") or kwargs.get("call_id")
        if call_id:
            return f"{scope_prefix}call:{call_id}"
        index = kwargs.get("index")
        if index is not None:
            return f"{scope_prefix}idx:{index}"
        return None

    def _find_tool_key(self, tool_name: str, kwargs: dict[str, Any]) -> Optional[str]:
        key = self._identity_tool_key(kwargs)
        if key is not None and key in self._tools:
            return key
        for candidate in reversed(self._tool_order):
            entry = self._tools.get(candidate)
            if entry and entry.name == tool_name and entry.status == "running":
                return candidate
        for candidate in reversed(self._tool_order):
            entry = self._tools.get(candidate)
            if entry and entry.name == tool_name:
                return candidate
        return None

    def _extract_error_summary(self, result: Any) -> str:
        """Pull a short error line out of a tool result for the failure row.

        Tool results are typically JSON-encoded by the registry's
        error-wrapping path (``{"success": False, "error": "..."}``)
        or plain strings for legacy tools. We try the JSON ``error``
        field first, then fall back to the raw text, and finally
        compact + cap the result.
        """
        if result is None:
            return ""
        text = ""
        if isinstance(result, str):
            stripped = result.strip()
            if stripped.startswith("{"):
                try:
                    import json as _json
                    parsed = _json.loads(stripped)
                    if isinstance(parsed, dict):
                        err = parsed.get("error") or parsed.get("message") or ""
                        if err:
                            text = str(err)
                except ValueError:
                    text = stripped
            if not text:
                text = stripped
        elif isinstance(result, dict):
            text = str(
                result.get("error") or result.get("message") or result,
            )
        else:
            text = str(result)
        text = re.sub(r"\s+", " ", text).strip()
        cap = int(self.config.error_summary_max_len or 0)
        if cap > 0 and len(text) > cap:
            text = text[: max(0, cap - 1)] + "…"
        return text

    def _preview_text(self, preview: Optional[str], args: Optional[dict]) -> str:
        text = str(preview or "")
        if not text and isinstance(args, dict) and args:
            keys = ", ".join(str(k) for k in list(args.keys())[:4])
            text = f"args: {keys}"
        text = re.sub(r"\s+", " ", text).strip()
        cap = int(self.config.preview_max_len or 0)
        if cap > 0 and len(text) > cap:
            text = text[: max(0, cap - 3)] + "..."
        return text

    def _compact_text(self, text: str, cap: int) -> str:
        text = self._MEDIA_RE.sub("", text or "")
        text = re.sub(r"\s+", " ", text).strip()
        if cap > 0 and len(text) > cap:
            text = "..." + text[-max(0, cap - 3):]
        return text


    def _render(self) -> str:
        # Advance animation frame on every render call
        self._frame = (self._frame + 1) % len(self._SPINNER)
        now = time.monotonic()

        lines: list[str] = []
        lines.append(f"**{t('gateway.status_card.heading')}**")
        lines.append(self._status_line())

        if self.config.verbose and self._tool_order:
            lines.append("")
            # Show a spinner next to the header while any tool is still running
            running_any = any(
                self._tools[k].status == "running" for k in self._tool_order
            )
            header_spinner = f" {self._SPINNER[self._frame]}" if running_any else ""
            lines.append(f"**🛠 {t('gateway.status_card.tools_heading')}**{header_spinner}")
            order = self._tool_order[-max(1, int(self.config.max_tools or 6)):]
            hidden = max(0, len(self._tool_order) - len(order))
            if hidden:
                lines.append(f"- {t('gateway.status_card.tools_hidden', count=hidden)}")
            for key in order:
                lines.append(self._render_tool_line(self._tools[key], self._frame, now))
        return "\n".join(lines).strip()

    @staticmethod
    def _resolve_tool_emoji(entry: ToolStatusEntry) -> str:
        """Pick the per-tool emoji for a status-card row.

        Resolution order:

        1. Active skin override on the tool name (user preference wins).
        2. Subclassified emoji for ``terminal`` / ``read_file`` based
           on the call's preview text — breaks the "wall of identical
           icons" problem for the two highest-volume tools.
        3. Tool-registry default (``registry.get_emoji``).
        4. ⚡ fallback (matches ``get_tool_emoji``'s documented default).

        Lazy import keeps this module importable in non-CLI / non-gateway
        contexts.
        """
        from agent.display import _get_skin, get_tool_emoji

        skin = _get_skin()
        if skin and skin.tool_emojis and skin.tool_emojis.get(entry.name):
            return skin.tool_emojis[entry.name]
        if entry.name == "terminal":
            return _terminal_emoji_for_command(entry.preview)
        if entry.name == "read_file":
            return _read_file_emoji_for_path(entry.preview)
        return get_tool_emoji(entry.name)

    @classmethod
    def _render_tool_line(
        cls,
        entry: ToolStatusEntry,
        frame: int = 0,
        now: Optional[float] = None,
    ) -> str:
        if entry.status == "running":
            icon = cls._SPINNER[frame % len(cls._SPINNER)]
        elif entry.status == "failed":
            icon = "❌"
        else:
            icon = "✅"
        tool_emoji = cls._resolve_tool_emoji(entry)
        parts: list[str] = [f"{icon} {tool_emoji} `{entry.name}`"]
        if entry.preview:
            parts.append(entry.preview)
        if entry.status == "running":
            if now is not None and entry.started_at:
                elapsed = now - entry.started_at
                parts.append(f"{elapsed:.1f}s…")
        elif entry.duration is not None:
            parts.append(f"{entry.duration:.1f}s")
        line = f"- {' · '.join(parts)}"
        if entry.status == "failed" and entry.error_summary:
            line += f"  ← {entry.error_summary}"
        return line

    def _status_line(self) -> str:
        if self._finished:
            return self._final_summary_line()
        if self._commentary:
            return self._compact_text(
                self._commentary, self.config.assistant_preview_max_len,
            )
        # Pure streaming-only activation: don't echo the answer text into
        # the status card, because the final-answer card will deliver the
        # full content. Showing it twice is the duplication the user
        # called out as "reading difficulty".
        if self._streaming_only_activation and not self._tool_order:
            return t("gateway.status_card.generating")
        if self._assistant_text:
            return self._compact_text(
                self._assistant_text, self.config.assistant_preview_max_len,
            )
        return t("gateway.status_card.working")

    def _final_summary_line(self) -> str:
        n_tools = len(self._tool_order)
        n_failed = sum(
            1 for entry in self._tools.values() if entry.status == "failed"
        )
        if n_tools == 0:
            return f"✅ {t('gateway.status_card.answer_below')}"
        total_duration = 0.0
        for entry in self._tools.values():
            if entry.duration is not None:
                total_duration += float(entry.duration)
        # Prefix reflects the worst tool outcome; the card body still
        # lists each tool's status individually.
        prefix = "⚠️" if n_failed else "✅"
        bits = [t("gateway.status_card.tools", count=n_tools)]
        if n_failed:
            bits.append(t("gateway.status_card.failed", count=n_failed))
        if total_duration > 0:
            bits.append(f"{total_duration:.1f}s")
        bits.append(t("gateway.status_card.answer_below"))
        return f"{prefix} {' · '.join(bits)}"

    def _should_flush(self, *, immediate: bool = False) -> bool:
        if self._disabled:
            return False
        if not self._active or not self._dirty:
            return False
        if immediate:
            return True
        return (time.monotonic() - self._last_flush) >= max(
            0.1, float(self.config.edit_interval or 0.5),
        )

    async def _flush(self, *, finalize: bool, force: bool = False) -> None:
        if self._disabled:
            return
        if not self._active or (not self._dirty and not force):
            return
        content = self._render()
        try:
            if self._message_id is None:
                metadata = dict(self.metadata)
                metadata["expect_edits"] = True
                result = await self.adapter.send(
                    self.chat_id,
                    content,
                    metadata=metadata or None,
                )
                if not getattr(result, "success", False):
                    logger.debug("turn status card send failed: %s", getattr(result, "error", ""))
                    if not getattr(result, "retryable", False):
                        self._disabled = True
                        self._dirty = False
                    return
                message_id = getattr(result, "message_id", None)
                if message_id:
                    self._message_id = str(message_id)
                    logger.info(
                        "turn status card created: chat=%s message=%s tools=%d",
                        self.chat_id,
                        self._message_id,
                        len(self._tool_order),
                    )
            else:
                kwargs = {
                    "chat_id": self.chat_id,
                    "message_id": self._message_id,
                    "content": content,
                    "finalize": finalize,
                }
                if self.metadata and self._edit_message_accepts_metadata():
                    kwargs["metadata"] = self.metadata
                result = await self.adapter.edit_message(**kwargs)
                if not getattr(result, "success", False):
                    logger.debug("turn status card edit failed: %s", getattr(result, "error", ""))
                    if not getattr(result, "retryable", False):
                        self._disabled = True
                        self._dirty = False
                    return
                logger.info(
                    "turn status card %s: chat=%s message=%s tools=%d",
                    "finalized" if finalize else "updated",
                    self.chat_id,
                    self._message_id,
                    len(self._tool_order),
                )
            self._dirty = False
            self._last_flush = time.monotonic()
        except Exception:
            logger.debug("turn status card flush failed", exc_info=True)

    def _edit_message_accepts_metadata(self) -> bool:
        if self._edit_accepts_metadata is not None:
            return self._edit_accepts_metadata
        try:
            params = inspect.signature(self.adapter.edit_message).parameters
            self._edit_accepts_metadata = (
                "metadata" in params
                or any(
                    param.kind is inspect.Parameter.VAR_KEYWORD
                    for param in params.values()
                )
            )
        except (TypeError, ValueError):
            self._edit_accepts_metadata = False
        return self._edit_accepts_metadata


__all__ = [
    "ToolStatusEntry",
    "TurnStatusCardConfig",
    "TurnStatusCardCoordinator",
]


def maybe_start_turn_status_card(runner: Any, turn_ctx: Any, disp: Any, source: Any) -> None:
    """Put a ``TurnStatusCardCoordinator`` in ``turn_ctx.turn_status_card_holder`` when the
    delivering adapter supports one (``SUPPORTS_TURN_STATUS_CARD``) and at least one progress
    surface — tool progress, thinking, interim messages or streaming — is on for the turn. The card
    then replaces those bubbles with one editable AI Card (tool lifecycle, commentary, answer)."""
    adapter = runner._delivery_adapter_for(source)
    if adapter is None or getattr(adapter, "SUPPORTS_TURN_STATUS_CARD", False) is not True:
        return
    from gateway.config import StreamingConfig
    from gateway.session_identity import identity_of
    platform_streaming = disp.resolve_display_setting(disp.user_config, disp.platform_key, "streaming")
    identity = identity_of(source)
    profile = identity.runtime_profile if identity is not None else (
        getattr(source, "profile", None) or getattr(adapter, "_owner_profile", None))
    streaming_config = getattr(runner.config, "streaming", None)
    if profile in {"xcx", "mmpf"}:
        from gateway.run_config_loaders import streaming_config_for_source
        streaming_config = streaming_config_for_source(runner, source)
    streaming = (streaming_config or StreamingConfig()).enabled_for(platform_streaming)
    additional_surface = (disp.tool_progress_enabled or disp._thinking_enabled
                          or disp.interim_assistant_messages_enabled)
    if profile in {"xcx", "mmpf"} and streaming and not additional_surface:
        return
    if not (additional_surface or streaming):
        return
    preview_len = disp.resolve_display_setting(disp.user_config, disp.platform_key, "tool_preview_length", 0)
    try:
        preview_len = int(preview_len or 40)
    except (TypeError, ValueError):
        preview_len = 40
    session_key = getattr(turn_ctx, "session_key", None)
    session_state = runner._peek_session_state(session_key) if session_key else None
    verbose = bool(session_state and session_state.conversation.status_card_verbose)
    turn_ctx.turn_status_card_holder[0] = TurnStatusCardCoordinator(
        adapter=adapter,
        chat_id=source.chat_id,
        metadata=turn_ctx._progress_metadata,
        config=TurnStatusCardConfig(
            edit_interval=0.5,
            preview_max_len=preview_len if preview_len > 0 else 40,
            verbose=verbose,
        ),
    )


async def finish_turn_status_card(card: Optional[TurnStatusCardCoordinator], task: Any) -> None:
    """Finalize the turn's card and drain its edit loop so the closing edit lands before cleanup."""
    import asyncio
    from contextlib import suppress

    if card is not None:
        try:
            card.finish()
        except Exception:
            logger.debug("turn status card finish failed", exc_info=True)
    if task:
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except (TimeoutError, asyncio.CancelledError):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def record_turn_outcome(adapter: Any, source: Any, response: Any, *, interrupted: bool) -> None:
    """Tell an adapter with outcome reactions (``set_pending_reply_state``) how the turn ended, so its
    final reaction shows done / error / interrupted."""
    if adapter is None or not hasattr(adapter, "set_pending_reply_state"):
        return
    failed = isinstance(response, dict) and response.get("completed") is False
    adapter.set_pending_reply_state(
        source.chat_id, "interrupted" if interrupted else "error" if failed else "success")


_SUBAGENT_TOOL_EVENTS = {"subagent.tool": "tool.started", "subagent.tool.completed": "tool.completed"}
_SUBAGENT_TEXT_EVENTS = frozenset({"subagent.start", "subagent.progress", "subagent.thinking"})


def _notify_tool_stage(turn: Any, event_type: str, tool_name: Optional[str], preview: Optional[str]) -> None:
    """Stage-aware reaction on the user's message (adapters with ``notify_tool_started``), whatever
    the progress surface: it updates even with tool progress off and no card."""
    if event_type not in {"tool.started", "subagent.tool"} or not tool_name:
        return
    adapter = turn._runner._delivery_adapter_for(turn._ctx.source)
    if adapter is None or not hasattr(adapter, "notify_tool_started"):
        return
    try:
        adapter.notify_tool_started(turn._ctx.source.chat_id, tool_name, preview=preview)
    except Exception:
        logger.debug("notify_tool_started failed for %s", tool_name, exc_info=True)


def _card_tool_event(turn: Any, card: TurnStatusCardCoordinator, event_type: str, tool_name: Optional[str],
                     preview: Optional[str], args: Any, kwargs: dict) -> None:
    """Tool lifecycle on the card. The card renders progress itself (even with tool progress off),
    except a clarify prompt (send_clarify is its rendering) and calls fired after a stop."""
    ctx = turn._ctx
    if ctx._native_slack_task_cards:
        return
    if event_type == "tool.completed":
        card.on_tool_progress(event_type, tool_name, preview, args, **kwargs)
        if not ctx.long_tool_hint_fired[0]:
            turn._progress_onboarding_hint(kwargs)
    elif event_type == "tool.started" and tool_name != "clarify" and not turn._agent_interrupted():
        card.on_tool_progress(event_type, tool_name, preview, args, **kwargs)


def turn_card(ctx: Any) -> Any:
    """The turn's status card, or None. These hooks sit in upstream's turn path, which also builds lean
    contexts without the fork's holder (local-viewer turns, their tests): no holder means no card."""
    holder = getattr(ctx, "turn_status_card_holder", None)
    return holder[0] if holder else None


def route_progress_event(turn: Any, event_type: str, tool_name: Optional[str], preview: Optional[str],
                         args: Any, kwargs: dict) -> bool:
    """``TurnRunner.progress_callback`` hook. Fires stage reactions, then — when the turn has a status
    card — renders the event on the card and returns True: the card replaces progress bubbles, and
    subagent tool/commentary events show only there. False hands the event to the normal path."""
    ctx = turn._ctx
    if not ctx._run_still_current():
        return False
    _notify_tool_stage(turn, event_type, tool_name, preview)
    card = turn_card(ctx)
    if card is None:
        return False
    if event_type in _SUBAGENT_TOOL_EVENTS:
        card.on_tool_progress(_SUBAGENT_TOOL_EVENTS[event_type], tool_name, preview, args, **kwargs)
    elif event_type in _SUBAGENT_TEXT_EVENTS:
        text = preview or tool_name or ""
        if text:  # delegate_tool_progress already prefixes its batch lines with 🔀
            card.on_commentary(text if text.startswith("🔀") else f"🔀 {text}")
    elif event_type == "_thinking" or tool_name == "_thinking":
        thinking = (preview if tool_name == "_thinking" else tool_name) if ctx._thinking_enabled else None
        if thinking:
            card.on_tool_progress(event_type, tool_name, f"💬 {thinking}", args, **kwargs)
    else:
        _card_tool_event(turn, card, event_type, tool_name, preview, args, kwargs)
    return True


def card_takes_interim(ctx: Any, text: str, already_streamed: bool) -> bool:
    """Interim assistant commentary renders in the turn's status card, not as separate status text."""
    card = turn_card(ctx)
    if card is None:
        return False
    if already_streamed:
        card.on_delta(None)
    else:
        card.on_commentary(text)
    return True
