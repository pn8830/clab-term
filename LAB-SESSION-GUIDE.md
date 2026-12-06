# Writing lab commands for clab-term

The user now runs lab commands in **clab-term**, a terminal app (`clab-term` in WSL) that runs commands on containerlab
nodes. From now on, write every "run this on a node" instruction in clab-term format instead of `./show.sh` /
`sudo docker exec` form, so the user can paste it straight into the app.

## Format

```
<node> <command>
[<node> <node> ...] <command>
```

- No quotes and no escaping. Everything after the node part goes to the node's CLI exactly as typed, including EOS
  pipes: `leaf1 show running-config | section router bgp`.
- Node names are the short names from the topology file (`spine1`, `leaf1`, `host1`, ...), not the container names
  (`clab-evpn-leaf1`). clab-term rediscovers nodes at startup and on `:refresh`, so newly added nodes work as-is.
- Several nodes: `[leaf1 leaf2] show bgp evpn summary`. Commas are OK: `[leaf1, leaf2]`. Output comes back per node,
  in the order listed, with a `### node# command` header on each.
- Patterns: `all` (every node, including hosts), `leaf*`, `spine*`, `spine?`.
- cEOS nodes run the command in EOS privileged mode (`Cli -p 15 -c`). Linux hosts (busybox) run it with `sh -c`, so
  shell commands work there: `host1 ip -4 addr show eth1`, `host1 ping -c 3 <host2-ip>`.
- `# text` is a comment: it's printed in the output and nothing runs. Use it for step markers.
- An empty line adds a blank line to the output (to separate steps).

## Converting from the old style

| Old | clab-term |
|---|---|
| `./show.sh leaf2 "show bgp summary"` | `leaf2 show bgp summary` |
| `./show.sh leaf1 "show ip route 10.0.0.12"` + same on leaf2 | `[leaf1 leaf2] show ip route 10.0.0.12` |
| one command on all four switches | `[spine* leaf*] show version \| include uptime` |
| `sudo docker exec clab-evpn-host1 ping -c 3 <host2-ip>` | `host1 ping -c 3 <host2-ip>` |
| `./verify1.sh` (list of show.sh lines) | a block of clab-term lines, one per command (see example) |

When a table in the lab notes lists bare EOS commands (`show bfd peers`), say which node(s) to run them on, or give the
full clab-term line.

## Example verification block

```
# --- stage 1: underlay ---
[leaf1 spine1] show ip bgp summary
leaf1 show bfd peers
leaf1 show ip route 10.0.0.12
leaf1 show ip bgp 10.0.0.12/32
leaf1 ping 10.0.0.12 source 10.0.0.11 repeat 3
```

Prefer one multi-node line over repeated single-node lines when the user should compare devices side by side
(`[leaf1 leaf2] show vxlan vtep`).

## What still needs the shell scripts

- **Config changes**: clab-term sends one line per command, so multi-line `configure ... end` blocks can't go through
  it. Keep using `./apply.sh <stage>` and the `stageN/*.cfg` files for config.
- **Interactive sessions**: `sudo docker exec -it clab-evpn-leaf1 Cli` (an interactive prompt, `watch`, `bash`).
- **Commands that never end**: each command has a 30 s timeout (the user can change it with `:timeout N`) and output
  only shows when the command finishes. Always give a count: EOS `ping ... repeat 3`, Linux `ping -c 3`. Don't use
  `monitor`/`tcpdump` without a count/limit.
- Lab lifecycle (`clab deploy/destroy`, `./wait.sh`) runs in bash as before.

## Built-ins (user side, for reference)

`:help`, `:refresh` (re-scan after redeploy), `:clear`, `:nodes`, `:timeout <sec>`, `:quit`.
