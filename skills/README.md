# vtune-lite agent skill

The `vtune-lite` skill lets a shell-capable AI agent (Claude Code, Codex, GitHub Copilot, and others) use Intel® VTune™
Lite (command `vtune-lite`) to profile Intel® GPU applications and explain the results. The agent runs `vtune-lite`
itself, reads the result files with standard shell tools, and bases its answer on the numbers in them.

```
Agent ── loads ──▶ SKILL.md
  └─ shell ──▶ vtune-lite ... --result-dir R ./app      (collect)
           └─▶ head, grep, python3 ... R                (read)
```

The skill is plain text, in `skills/vtune-lite/`:

- `SKILL.md`: which flags answer which question, how to run vtune-lite, how to check the results, and the common
  pitfalls.
- `references/reading-results.md`: the layout of each result file, and what its numbers mean.
- `references/long-running.md`: how to profile an application that does not end (start it in a session, stop the
  session, wait for the results, and end the application).
- `references/remote-and-windows.md`: profiling on a remote GPU host over ssh, and on Windows.

The files address the agent ("you" is the agent), but they also serve people as a short guide to vtune-lite's result
files.

## Usage

With the skill installed, ask the agent in plain words, for example: "Profile ./app and tell me the top performance
problems, with evidence." The agent picks the runs and reports each finding with the number and the file it comes
from. Depending on your client's settings, it asks you to approve each command before running it.

## Install the skill

In the commands below, `<skill>` is the absolute path of the skill directory:
`<prefix>/share/vtune-lite/skills/vtune-lite` for an installed vtune-lite, or `$PWD/skills/vtune-lite` in a source
checkout. A relative path would create a broken link.

Link the skill directory into the client's skills directory, under the name `vtune-lite`:

| Client | For all your projects | For one repository |
|---|---|---|
| Claude Code | `~/.claude/skills/` | `.claude/skills/` |
| Codex | `~/.agents/skills/` | `.agents/skills/` |
| GitHub Copilot (CLI and IDE agent mode) | `~/.copilot/skills/` or `~/.agents/skills/` | `.github/skills/` |

These are the directories each client documented at the time of writing. If a client does not find the skill, check
its documentation.

```sh
mkdir -p ~/.claude/skills ~/.agents/skills
ln -sfn "<skill>" ~/.claude/skills/vtune-lite
ln -sfn "<skill>" ~/.agents/skills/vtune-lite   # Codex and Copilot
```

If an earlier copy of the skill is already there, delete it first; otherwise `ln` creates the link inside it.

On Windows, create a directory junction in PowerShell. A junction needs neither Developer Mode nor administrator rights,
and, like a link, it always reflects updates to the skill:

```powershell
New-Item -ItemType Directory -Force "$HOME\.claude\skills", "$HOME\.agents\skills"
New-Item -ItemType Junction -Path "$HOME\.claude\skills\vtune-lite" -Target "<skill>"
New-Item -ItemType Junction -Path "$HOME\.agents\skills\vtune-lite" -Target "<skill>"
```

A copy also works (`Copy-Item -Recurse "<skill>" "$HOME\.claude\skills\vtune-lite"`), but you must re-copy it to
pick up updates. To update a copy, delete it first; otherwise `Copy-Item` puts the new copy inside the old one.

### In a repository

A link that you commit to a repository points to a path on your own machine, so it is broken in every other checkout.
Commit a copy instead. For example, for the Copilot cloud agent, which reads only the repository's `.github/skills/`:

```sh
rm -rf .github/skills/vtune-lite && mkdir -p .github/skills && cp -r "<skill>" .github/skills/vtune-lite
```

## GPU on another machine

The agent and the skill stay on your machine. The agent runs vtune-lite on the GPU host and reads the results there,
through `ssh host ...`. The host therefore needs vtune-lite, and you need a key-based ssh login to it. The skill's
`references/remote-and-windows.md` covers the commands and the pitfalls (quoting, oneAPI's `setvars.sh`, long-running
applications).

## Security

The agent runs vtune-lite and your application with your privileges, subject to the client's approval prompt. See "Agent
skill" in `doc/secure_deployment.md` (installed as `share/doc/vtune-lite/secure_deployment.md`) for what that means and
what result data reaches the model.
