# clab-term

A small terminal UI for running commands on [containerlab](https://containerlab.dev) nodes, without quoting or
`docker exec` boilerplate:

```
leaf2 show ip route
[leaf1 leaf2] show bgp evpn summary
[leaf*, spine1] show version | include uptime
host1 ping -c 3 192.168.10.12
all show clock
```

Nodes are discovered with `clab inspect --all`, so every running lab is available by its short node names
(`lab/node` when names collide across labs). The command runs in the node's native CLI: `Cli -p 15 -c` on cEOS,
`sr_cli` on SR Linux, `vtysh -c` on FRR, `sh -c` on anything else (e.g. busybox hosts).

## Install

Prerequisites: Python 3.10+, containerlab and Docker. Either be in the `docker` group or have passwordless `sudo`
(clab-term falls back to `sudo -n` and never prompts for a password).

**With pipx (recommended):**

```bash
sudo apt install pipx && pipx ensurepath   # once, then open a new shell
pipx install git+https://github.com/pn8830/clab-term.git
pipx upgrade clab-term                      # later, to update
```

**From a clone** (venv inside the clone, launcher in `~/.local/bin`):

```bash
sudo apt install python3-venv
git clone https://github.com/pn8830/clab-term.git && cd clab-term && ./install.sh
```

The launcher points at the clone: if you move it, re-run `./install.sh`.

## Usage

`clab-term` starts the TUI. `clab-term leaf1 show ip route` runs a single line and prints the result (one-shot mode).

- `node command`, `[node node ...] command`, patterns `all`, `leaf*`, `spine?`. Commas in the list are fine.
- Output comes back per node, in the order listed, under a `### node# command` header.
- `# text` is printed as a comment; an empty line adds a blank line.
- Each command has a 30 s timeout and output appears when it finishes, so give pings a count.
- Built-ins: `:help`, `:refresh` (re-scan after a redeploy), `:clear`, `:nodes`, `:timeout <sec>`, `:quit`.
- History is kept in `~/.local/state/clab-term/history`.

Multi-line configuration and interactive sessions (`docker exec -it ... Cli`) are out of scope.

[LAB-SESSION-GUIDE.md](LAB-SESSION-GUIDE.md) is a note for AI assistants explaining how to write lab instructions in
clab-term format.
