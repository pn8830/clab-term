#!/usr/bin/env python3
"""clab-term: a small TUI for running commands on containerlab nodes.

Input format (no shell quoting needed):

    leaf2 show ip route
    [leaf1 leaf2] show ip bgp summary
    [leaf*, spine1] show version | include uptime
    all show clock

Built-ins start with ':'  (:help, :refresh, :clear, :nodes, :timeout N, :quit)
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

__version__ = "0.8.0"

HISTORY_FILE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "clab-term" / "history"
HISTORY_MAX = 1000


def load_history() -> list[str]:
    try:
        lines = HISTORY_FILE.read_text().splitlines()
    except OSError:
        return []
    return [ln for ln in lines if ln.strip()][-HISTORY_MAX:]


def save_history(history: list[str]) -> None:
    try:
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_FILE.write_text("\n".join(history[-HISTORY_MAX:]) + "\n")
    except OSError:
        pass

# --------------------------------------------------------------------------- #
# Topology discovery
# --------------------------------------------------------------------------- #

# How to run a command inside each node kind. The command string is passed as
# a single argv element, so pipes/quotes reach the node CLI untouched.
KIND_EXEC: dict[str, list[str]] = {
    "ceos": ["Cli", "-p", "15", "-c"],
    "arista_ceos": ["Cli", "-p", "15", "-c"],
    "nokia_srlinux": ["sr_cli"],
    "srl": ["sr_cli"],
    "frr": ["vtysh", "-c"],
}
DEFAULT_EXEC = ["sh", "-c"]


@dataclass
class Node:
    lab: str
    short: str       # e.g. leaf1
    container: str   # e.g. clab-evpn-leaf1
    kind: str
    image: str
    state: str
    ipv4: str

    def exec_argv(self, docker: list[str], command: str) -> list[str]:
        return [*docker, "exec", self.container, *KIND_EXEC.get(self.kind, DEFAULT_EXEC), command]


def _short_name(container: str, lab: str) -> str:
    for prefix in (f"clab-{lab}-", f"{lab}-"):
        if container.startswith(prefix):
            return container[len(prefix):]
    return container


async def _run(argv: list[str], timeout: float | None = None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"timed out after {timeout:g}s"
    return proc.returncode or 0, out.decode(errors="replace")


async def detect_docker() -> list[str]:
    """Plain `docker` if the user can talk to the daemon, otherwise `sudo -n docker`."""
    rc, _ = await _run(["docker", "ps", "-q"], timeout=10)
    return ["docker"] if rc == 0 else ["sudo", "-n", "docker"]


async def discover() -> tuple[list[Node], str | None]:
    """Return (nodes, error) from `clab inspect --all --format json`."""
    clab = shutil.which("clab") or shutil.which("containerlab")
    if not clab:
        return [], "clab/containerlab not found in PATH"
    rc, out = await _run([clab, "inspect", "--all", "--format", "json"], timeout=30)
    if rc != 0:
        rc, out = await _run(["sudo", "-n", clab, "inspect", "--all", "--format", "json"], timeout=30)
    if rc != 0:
        return [], f"clab inspect failed: {out.strip()}"
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError as exc:
        return [], f"cannot parse clab inspect output: {exc}"

    # Newer clab: {"lab": [nodes...]}; older clab: {"containers": [nodes...]}
    entries = []
    for value in data.values() if isinstance(data, dict) else []:
        if isinstance(value, list):
            entries.extend(value)

    nodes = [
        Node(
            lab=e.get("lab_name", ""),
            short=_short_name(e.get("name", ""), e.get("lab_name", "")),
            container=e.get("name", ""),
            kind=e.get("kind", ""),
            image=e.get("image", ""),
            state=e.get("state", ""),
            ipv4=e.get("ipv4_address", ""),
        )
        for e in entries
    ]
    nodes.sort(key=lambda n: (n.lab, n.short))
    return nodes, None


# --------------------------------------------------------------------------- #
# Input parsing
# --------------------------------------------------------------------------- #


class ParseError(Exception):
    pass


def parse_line(line: str) -> tuple[list[str], str]:
    """Split a line into (target tokens, command). The command keeps its original text."""
    line = line.strip()
    if line.startswith("["):
        end = line.find("]")
        if end < 0:
            raise ParseError("missing closing ']'")
        targets = [t for t in line[1:end].replace(",", " ").split() if t]
        command = line[end + 1:].strip()
        if not targets:
            raise ParseError("empty node list []")
    else:
        parts = line.split(maxsplit=1)
        targets = parts[:1]
        command = parts[1].strip() if len(parts) > 1 else ""
    if not command:
        raise ParseError("no command given")
    return targets, command


def resolve(targets: list[str], nodes: list[Node]) -> tuple[list[Node], list[str]]:
    """Map target tokens to nodes. Returns (found nodes, error messages).

    A token can be a short name (leaf1), a full container name (clab-evpn-leaf1),
    lab/node (evpn/leaf1), a glob (leaf*), or 'all'.
    """
    found: list[Node] = []
    errors: list[str] = []

    def add(node: Node) -> None:
        if node not in found:
            found.append(node)

    for tok in targets:
        if tok in ("all", "*"):
            matches = list(nodes)
        elif any(c in tok for c in "*?["):
            matches = [n for n in nodes if fnmatch.fnmatchcase(n.short, tok)]
        elif "/" in tok:
            lab, _, short = tok.partition("/")
            matches = [n for n in nodes if n.lab == lab and n.short == short]
        else:
            matches = [n for n in nodes if tok in (n.short, n.container)]

        if not matches:
            errors.append(f"node not found: {tok}")
        elif len(matches) > 1 and not any(c in tok for c in "*?[") and tok not in ("all", "*"):
            labs = ", ".join(f"{n.lab}/{n.short}" for n in matches)
            errors.append(f"ambiguous node {tok!r} (use one of: {labs})")
        else:
            for n in matches:
                add(n)
    return found, errors


async def run_on_nodes(nodes: list[Node], command: str, docker: list[str], timeout: float):
    """Run concurrently; yield (node, rc, output) in the order nodes were given."""
    results = await asyncio.gather(*(_run(n.exec_argv(docker, command), timeout) for n in nodes))
    return [(n, rc, out) for n, (rc, out) in zip(nodes, results)]


# --------------------------------------------------------------------------- #
# TUI
# --------------------------------------------------------------------------- #

HELP = """\
Usage:
  <node> <command>                  leaf2 show ip route
  [<node> <node> ...] <command>     [leaf1 leaf2] show ip bgp summary
  Node patterns: all, leaf*, spine?, evpn/leaf1, clab-evpn-leaf1
  Pipes go to the node CLI as-is:   leaf1 show run | section bgp
  Comments are echoed, not run:     # --- before shutting spine1 ---
  Empty line adds a blank line to the output

Built-ins:
  :help  :refresh  :clear  :nodes  :timeout <sec>  :quit

Keys: Tab complete node, then command · Right accept whole suggestion · Up/Down history
      PgUp/PgDn scroll output
      F6/Shift+F6 next/prev pane · Esc back to input · F2 nodes pane (again: back to input)
      Ctrl+L clear · Ctrl+R refresh · Ctrl+Q quit
Nodes pane: Space marks/unmarks a node · Enter puts the marked nodes (or the current one)
into the input, ready for a command. The pane hides itself when a command runs."""


def build_app():
    from rich.text import Text
    from textual import on, work
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.suggester import Suggester
    from textual.widgets import DataTable, Footer, Header, Input, RichLog

    class NodeSuggester(Suggester):
        """Suggest from history first, then complete node names in the target position."""

        def __init__(self, app: "ClabTerm") -> None:
            super().__init__(use_cache=False, case_sensitive=True)
            self._app = app

        async def get_suggestion(self, value: str) -> str | None:
            for past in reversed(self._app.history):
                if past.startswith(value) and past != value:
                    return past
            names = sorted({n.short for n in self._app.nodes}) + ["all"]
            if value.startswith("["):
                if "]" in value:
                    return None
                cut = max(value.rfind(" "), value.rfind(","), 0) + 1
                prefix, partial = value[:cut], value[cut:]
                listed = set(prefix[1:].replace(",", " ").split())
                names = [n for n in names if n not in listed]
            elif " " not in value:
                prefix, partial = "", value
            else:
                return None
            if not partial:
                return None
            for name in names:
                if name.startswith(partial) and name != partial:
                    return prefix + name
            return None

    class CommandInput(Input):
        BINDINGS = [
            Binding("up", "history(-1)", "Prev", show=False),
            Binding("down", "history(1)", "Next", show=False),
            Binding("tab", "complete", "Complete", show=False),
        ]

        def action_complete(self) -> None:
            """Accept the suggestion one part at a time: first the node(s), then the command.

            Right still accepts the whole suggestion at once.
            """
            suggestion = self._suggestion
            if not suggestion:
                return
            app: ClabTerm = self.app  # type: ignore[assignment]
            if suggestion in app.history:
                # End of the target part: after ']' for a node list, else the first space.
                end = suggestion.find("]") + 1 if suggestion.startswith("[") else suggestion.find(" ")
                if 0 < end and len(self.value) < end:
                    suggestion = suggestion[:end] + " "
            elif not suggestion.startswith("["):
                suggestion += " "
            self.value = suggestion
            self.cursor_position = len(self.value)

        def action_history(self, step: int) -> None:
            app: ClabTerm = self.app  # type: ignore[assignment]
            if not app.history:
                return
            app.hist_pos = max(0, min(len(app.history), app.hist_pos + step))
            self.value = app.history[app.hist_pos] if app.hist_pos < len(app.history) else ""
            self.cursor_position = len(self.value)

    class NodeTable(DataTable):
        BINDINGS = [Binding("space", "toggle_mark", "Mark", show=False)]

        def action_toggle_mark(self) -> None:
            if self.row_count:
                app: ClabTerm = self.app  # type: ignore[assignment]
                app.toggle_mark(self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value)
                self.action_cursor_down()

    class ClabTerm(App):
        TITLE = f"clab-term v{__version__}"
        CSS = """
        #nodes { height: auto; max-height: 14; border: round $accent; }
        #nodes.hidden { display: none; }
        #out { height: 1fr; border: round $primary; }
        #cmd { height: 3; border: round $secondary; }
        #cmd:focus { border: round $accent; }
        #cmd > .input--placeholder { text-style: italic; }
        """
        BINDINGS = [
            Binding("f6", "focus_next", "Pane"),
            Binding("shift+f6", "focus_previous", "Prev pane", show=False),
            Binding("escape", "focus_input", "Input", show=False),
            Binding("pageup", "scroll_out('page_up')", show=False),
            Binding("pagedown", "scroll_out('page_down')", show=False),
            Binding("f2", "toggle_nodes", "Nodes"),
            Binding("ctrl+l", "clear", "Clear"),
            Binding("ctrl+r", "refresh", "Refresh nodes"),
            Binding("f1", "help", "Help"),
            Binding("ctrl+q", "quit", "Quit"),
        ]

        def __init__(self) -> None:
            super().__init__()
            self.nodes: list[Node] = []
            self.docker: list[str] = ["docker"]
            self.timeout: float = 30.0
            self.history: list[str] = load_history()
            self.hist_pos = len(self.history)
            self.marked: set[str] = set()  # containers marked with Space in the nodes pane

        def compose(self) -> ComposeResult:
            yield Header()
            yield NodeTable(id="nodes", cursor_type="row", zebra_stripes=True)
            yield RichLog(id="out", wrap=False, highlight=False, markup=False)
            yield CommandInput(placeholder="type: <node> <command>  or  [<node> <node>] <command>   —   Tab completes · F1 help",
                               id="cmd", suggester=NodeSuggester(self), select_on_focus=False)
            yield Footer()

        async def on_mount(self) -> None:
            table = self.query_one("#nodes", DataTable)
            table.border_title = "nodes"
            self._mark_col, *_ = table.add_columns(" ", "node", "kind", "state", "ipv4")
            self.query_one("#out", RichLog).border_title = "output"
            self.docker = await detect_docker()
            await self.action_refresh()
            self.query_one("#cmd", Input).focus()

        # ---- helpers ------------------------------------------------------- #
        def log_text(self, text: str, style: str = "") -> None:
            self.query_one("#out", RichLog).write(Text(text, style=style))

        def _fill_table(self) -> None:
            table = self.query_one("#nodes", DataTable)
            table.clear()
            self.marked &= {n.container for n in self.nodes}
            for n in self.nodes:
                state = Text(n.state, style="green" if n.state == "running" else "red")
                table.add_row(self._mark(n.container), self._label(n), n.kind, state,
                              n.ipv4.split("/")[0], key=n.container)
            labs = sorted({n.lab for n in self.nodes})
            self.sub_title = f"lab: {', '.join(labs)}" if labs else "no running labs"

        def _label(self, node: Node) -> str:
            """Name to type for a node: lab/node when several labs are running."""
            return f"{node.lab}/{node.short}" if len({n.lab for n in self.nodes}) > 1 else node.short

        def _mark(self, container: str) -> Text:
            return Text("✓", style="bold green") if container in self.marked else Text("")

        def toggle_mark(self, container: str) -> None:
            self.marked ^= {container}
            self.query_one("#nodes", DataTable).update_cell(container, self._mark_col, self._mark(container))

        # ---- actions ------------------------------------------------------- #
        def show_nodes(self, visible: bool) -> None:
            self.query_one("#nodes", DataTable).set_class(not visible, "hidden")

        def action_focus_input(self) -> None:
            self.query_one("#cmd", Input).focus()

        def action_scroll_out(self, direction: str) -> None:
            getattr(self.query_one("#out", RichLog), f"scroll_{direction}")()

        def action_toggle_nodes(self) -> None:
            """F2: show and focus the nodes pane; pressed there, hide it and go back to the input."""
            table = self.query_one("#nodes", DataTable)
            if table.has_focus:
                self.show_nodes(False)
                self.action_focus_input()
            else:
                self.show_nodes(True)
                table.focus()

        async def action_refresh(self) -> None:
            self.show_nodes(True)
            nodes, err = await discover()
            if err:
                self.log_text(f"error: {err}", "bold red")
            self.nodes = nodes
            self._fill_table()
            self.log_text(f"discovered {len(nodes)} node(s)", "dim")

        def action_clear(self) -> None:
            self.query_one("#out", RichLog).clear()

        def action_help(self) -> None:
            self.log_text(HELP, "cyan")

        @on(DataTable.RowSelected, "#nodes")
        def insert_nodes(self, event: DataTable.RowSelected) -> None:
            """Enter/click: put the marked nodes (or the row under the cursor) into the input."""
            picked = [n for n in self.nodes if n.container in self.marked] or \
                     [n for n in self.nodes if n.container == event.row_key.value]
            if not picked:
                return
            names = [self._label(n) for n in picked]
            inp = self.query_one("#cmd", Input)
            inp.value = f"{names[0]} " if len(names) == 1 else f"[{' '.join(names)}] "
            inp.cursor_position = len(inp.value)
            inp.focus()
            for container in list(self.marked):
                self.toggle_mark(container)

        # ---- command handling --------------------------------------------- #
        @on(Input.Submitted, "#cmd")
        async def submitted(self, event: Input.Submitted) -> None:
            line = event.value.strip()
            event.input.value = ""
            if not line:
                self.log_text("")  # blank line to visually separate groups of output
                return
            if not self.history or self.history[-1] != line:
                self.history.append(line)
                save_history(self.history)
            self.hist_pos = len(self.history)

            if line.startswith("#"):
                self.log_text(line, "italic green")  # comment: annotate the output, run nothing
                return
            if line.startswith(":"):
                await self.builtin(line[1:].split())
                return
            self.execute(line)

        async def builtin(self, args: list[str]) -> None:
            cmd = args[0] if args else ""
            if cmd in ("q", "quit", "exit"):
                self.exit()
            elif cmd in ("h", "help", "?"):
                self.action_help()
            elif cmd in ("r", "refresh"):
                await self.action_refresh()
            elif cmd in ("c", "clear"):
                self.action_clear()
            elif cmd == "nodes":
                self.action_toggle_nodes()
            elif cmd == "timeout" and len(args) == 2:
                try:
                    self.timeout = float(args[1])
                    self.log_text(f"timeout set to {self.timeout:g}s", "dim")
                except ValueError:
                    self.log_text("usage: :timeout <seconds>", "bold red")
            else:
                self.log_text(f"unknown built-in ':{' '.join(args)}' (try :help)", "bold red")

        @work(exclusive=False, group="exec")
        async def execute(self, line: str) -> None:
            self.log_text(f"» {line}", "bold")
            try:
                targets, command = parse_line(line)
            except ParseError as exc:
                self.log_text(f"error: {exc}", "bold red")
                return
            found, errors = resolve(targets, self.nodes)
            for err in errors:
                self.log_text(f"error: {err}", "bold red")
            if not found:
                return
            self.show_nodes(False)
            log = self.query_one("#out", RichLog)
            for node, rc, out in await run_on_nodes(found, command, self.docker, self.timeout):
                stamp = datetime.now().strftime("%H:%M:%S")
                log.write(Text.assemble((f"[{stamp}] ", "dim"), (f"### {node.short}# {command}", "bold yellow")))
                self.log_text(out.rstrip("\n") or "(no output)")
                if rc != 0:
                    self.log_text(f"[exit {rc}]", "red")
            self.log_text("")

    return ClabTerm()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


async def _oneshot(line: str) -> int:
    nodes, err = await discover()
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    try:
        targets, command = parse_line(line)
    except ParseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    found, errors = resolve(targets, nodes)
    for e in errors:
        print(f"error: {e}", file=sys.stderr)
    rc_all = 1 if errors else 0
    for node, rc, out in await run_on_nodes(found, command, await detect_docker(), 30):
        print(f"### {node.short}# {command}")
        print(out.rstrip("\n"))
        rc_all = rc_all or rc
    return rc_all


def main() -> None:
    if len(sys.argv) > 1:
        # One-shot mode: clab-term leaf1 show ip route
        sys.exit(asyncio.run(_oneshot(" ".join(sys.argv[1:]))))
    build_app().run()


if __name__ == "__main__":
    main()
