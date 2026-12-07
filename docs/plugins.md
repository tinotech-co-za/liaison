# Plugins

Liaison can be extended by separate Python packages called plugins. A plugin can add command line subcommands,
add MCP tools, and react to a small set of events such as "an entry was written" or "the server started".

Plugins are optional. With none installed, nothing changes.

## How a plugin is found

A plugin announces itself through the Python entry point group `liaison.plugins`. In the plugin's `pyproject.toml`:

```toml
[project.entry-points."liaison.plugins"]
hello = "liaison_hello:register"
```

The left side (`hello`) is the plugin's name. The right side points at a function called `register`. Liaison finds
installed plugins with `importlib.metadata`, loads them in alphabetical order of name, and calls each one's
`register(api)` once per process. Plugins load when you run the `liaison` command or the `liaison-mcp` server. They do
not load when another program simply imports the `liaison` module.

Install a plugin the way you install any package, for example `pip install liaison-hello`. Remove it with `pip uninstall`.

## `register(api)`

`register` receives one argument, `api`, with these members:

| Member | What it does |
|---|---|
| `api.version` | The plugin API version, an integer. Currently `1`. |
| `api.core_version` | The installed Liaison version, a string. |
| `api.name` | The name the plugin was registered under. |
| `api.require(n)` | Raises an error if the plugin API is older than `n`. Liaison then skips the plugin and says why. |
| `api.on(event, handler)` | Subscribe to an event. Also works as a decorator: `@api.on("after_append")`. |
| `api.add_command(name, *, help, configure, run)` | Add a subcommand to the `liaison` command. |
| `api.add_tool(fn, *, name=None, replace=False)` | Add an MCP tool to `liaison-mcp`. |
| `api.data_dir()` | A directory the plugin may use for its own files: `<LIAISON_HOME>/plugins/<name>/`. |

Registration is all or nothing. If `register` raises, nothing it registered before the error is kept.

## Events

A handler receives a single `ctx` object. Handlers should ignore attributes they do not recognise, because later
versions may add some.

| Event | `ctx` attributes | What a handler may return |
|---|---|---|
| `note_duplicate` | `candidate` (stored `Entry`), `kind`, `store` | `False` to skip a matching candidate, or `None` to leave it eligible |
| `before_append` | `entry`, `store`, `origin` | `None` to keep the entry as it is, or an `Entry` to write instead |
| `after_append` | `entry`, `store`, `origin` | nothing |
| `before_resume` | `store`, `agent`, `focus`, `conversation` | a one line string shown at the top of the resume brief, or `None` |
| `status_lines` | `store` | a string or a list of strings added to the status output |
| `doctor_lines` | `store`, `problem(text)` | a string or a list of strings added to `liaison doctor`; call `ctx.problem(text)` to report a problem |
| `after_capture` | `mode`, `written`, `quiet` | nothing |
| `server_start` | `surface`, `store_factory` | nothing |
| `server_stop` | `surface` | nothing |

Notes:

* A handler cannot stop an entry from being written. `before_append` may change an entry, never cancel it.
* Since 0.3.2, `note_duplicate` runs for each recent entry that already matches the note's kind, title, body and tags.
  A candidate is skipped if any handler returns `False`. Liaison checks older matches and writes a new note if none qualify.
* `origin` says where a write came from. It is `"local"` for entries Liaison writes itself. A plugin that writes
  entries through `Store.append(entry, origin="...")` chooses its own value, which lets its other handlers recognise them.
* `note_duplicate`, `before_append` and `after_append` run inline on the writing thread, so they must be quick and thread safe.
  All other events run with a time limit (5 seconds by default, `LIAISON_PLUGIN_TIMEOUT` to change it). A handler that
  overruns is abandoned for that call.
* Do not print to standard output from inside `liaison-mcp`. Standard output carries the MCP protocol.

## Example: a hello world subcommand

`liaison_hello.py`:

```python
def register(api):
    api.require(1)
    api.add_command(
        "hello",
        help="print a greeting",
        configure=_configure,
        run=_run,
    )


def _configure(parser):
    parser.add_argument("--name", default="world")


def _run(args):
    print(f"hello, {args.name}")
    return 0
```

`pyproject.toml` of the plugin:

```toml
[project]
name = "liaison-hello"
version = "0.1.0"
dependencies = ["liaison-sync"]

[project.entry-points."liaison.plugins"]
hello = "liaison_hello:register"
```

After installing it into the same environment as Liaison:

```console
$ liaison hello --name Ada
hello, Ada
$ liaison plugins
hello   liaison-hello 0.1.0   api 1   loaded   commands: hello
```

The `run` function receives the parsed arguments (including the global `--workspace`) and returns an exit code.
A plugin command cannot take the name of a built in command or of another plugin's command.

## Example: reacting to an event

```python
def register(api):
    @api.on("after_append")
    def count(ctx):
        # keep this fast; it runs on the writing thread
        with open(api.data_dir() / "writes.log", "a") as fh:
            fh.write(f"{ctx.entry.kind} {ctx.entry.id}\n")
```

## Names a plugin may import

These stay stable within a plugin API version:

* `liaison.schema.Entry` and `liaison.schema.Provenance`
* `liaison.store.Store`, `default_root`, `resolve_workspace`
* `liaison.retrieval.search`
* `liaison.handoff.build_brief`

`Store.live(kinds, where=fn)` and `build_brief(..., where=fn)` take an optional `where` predicate, a function from an
`Entry` to a bool, that narrows which entries are considered. Whether an entry has been superseded is still worked out
against the whole log.

Everything else in the `liaison` package is internal and may change in any release.

Entries keep fields they do not know about. A plugin may add its own fields to an `Entry`; Liaison writes them to the
log and returns them when it reads the entry back.

## Stability

* The event names, the `ctx` attributes listed above and the members of `api` do not change incompatibly while
  `api.version` stays `1`.
* New events, new `ctx` attributes and new optional parameters can appear without a version change.
* A breaking change raises the version. The previous version keeps working for one minor release and `liaison plugins`
  prints a deprecation notice.
* A plugin can also declare the version it was written for with `register.liaison_api = 1`. If it does not match,
  Liaison skips the plugin and reports the mismatch.

## Failure isolation

A plugin that is broken must not break Liaison.

* A plugin that fails to import, or whose `register` raises, is skipped. The reason is shown by `liaison plugins`
  and `liaison doctor`. Everything else keeps working.
* A handler that raises is ignored for that call. After three failures in a row it is switched off until the process ends.
* A handler subject to a time limit is abandoned when its time limit passes.
* A subcommand that fails prints one line to standard error and exits with status 1. No other command is affected.
* Failures are appended to `<LIAISON_HOME>/plugins.log`.

## Turning plugins off

| How | Effect |
|---|---|
| `LIAISON_NO_PLUGINS=1` | No plugin is discovered or loaded, in any process. |
| `liaison --no-plugins <command>` | Same, for one command. |
| `LIAISON_PLUGINS_DISABLE=hello,other` | Skip the named plugins only. |
| `pip uninstall <plugin>` | Removes the plugin. |

`liaison plugins` lists what was found and what happened to it. `liaison doctor` includes the same summary.
