# Security policy

## Reporting a vulnerability

Please report security problems privately. Do not open a public issue.

Use GitHub's private vulnerability reporting: open the **Security** tab of this repository, choose **Report a
vulnerability**, and describe the problem. Only the maintainers can see the report.

Include what you can of:

* the version (`liaison --version`) and your operating system and Python version,
* what you did, what you expected and what happened,
* a minimal way to reproduce it, if you have one,
* what an attacker could do with it.

We aim to acknowledge a report within 5 working days and to tell you what we plan to do within 14. We will credit you in
the release notes unless you ask us not to.

## Supported versions

Security fixes go into the latest released minor version. Please upgrade before reporting, and check that the problem
still reproduces.

| Version | Supported |
|---|---|
| 0.3.x | yes |
| older | no |

## What is in scope

Liaison runs on one machine and has no network service, so the interesting surface is local files and the processes that
touch them:

* **The store files** under `~/.liaison/` (or `LIAISON_HOME`): the entry log, the Markdown copies, the capture state, the
  session checkpoints and the lists that exclude projects and clients. Examples: a crafted entry or file name that writes
  outside the store, a file written with permissions wider than intended, or a malformed file that causes data loss.
* **The MCP server** (`liaison-mcp`): anything that lets a tool call read or write outside the resolved project's store,
  run a command, or corrupt the protocol stream.
* **Capture, which reads client transcripts and databases.** Examples: a crafted transcript, Cursor or OpenCode database
  row that causes code execution, a read or write outside what capture is meant to touch, or capture of content it should
  skip (hidden reasoning, tool results, tables other than the ones it selects).
* **`liaison setup`**, which edits client configuration files: anything that damages a file it should have left alone, or
  writes outside the intended locations.
* **Plugin loading**: anything that makes Liaison run code from a package that is not an installed plugin, or that ignores
  `LIAISON_NO_PLUGINS` or `LIAISON_PLUGINS_DISABLE`.

## What is out of scope

* Anything that needs an attacker who can already run code as your user or read your home directory. Liaison stores your
  context in plain files, readable by you and by programs you run. That is by design.
* The content of a conversation you chose to capture. Everything you type into a captured client is kept; exclude projects
  you do not want recorded (see "Privacy" in the README).
* Vulnerabilities in the AI clients, in the MCP SDK or in third-party plugins. Please report those to their own projects.
* A plugin you installed doing what a plugin can do. Plugins run with your permissions.

## Handling of reports

We will confirm the problem, prepare a fix, release it, and then publish an advisory describing it. If we decide a report
is not a vulnerability, we will say why.
