# DeepSeek Harness integration

DeepSeek Harness can use memdsl through its official MCP client bridge. No
memdsl storage, parser, authority, or review contract changes are required:
Harness starts `memdsl-mcp` over stdio and exposes its tools under a stable
server-qualified namespace.

## Install

```powershell
python -m pip install "memdsl[mcp]==0.10.0"
```

memdsl supports the MCP Python SDK 1.x and 2.x server class names. The core
parser and CLI continue to support Python 3.9+, while MCP requires Python
3.10+.

## Start with a read-only overlay

The repository ships
[`examples/deepseek-harness/memdsl.cordis.yml`](../examples/deepseek-harness/memdsl.cordis.yml).
From the repository root, preview or run it with:

```powershell
dsh web --patch .\examples\deepseek-harness\memdsl.cordis.yml --dump-config
dsh web --patch .\examples\deepseek-harness\memdsl.cordis.yml
```

The example uses the fictional `examples/alex` workspace. For a real
deployment, copy the overlay and replace that workspace argument with a
reviewed `.mem` workspace. Keep machine paths and private memory out of this
public repository.

The model sees tools such as:

- `mcp__memdsl__memory_catalog`
- `mcp__memdsl__memory_query`
- `mcp__memdsl__memory_trace`
- `mcp__memdsl__memory_explain`
- `mcp__memdsl__memory_check`

Call `memory_catalog` at session start, query with task nouns, use
`memory_explain` before citing a declaration, and call `memory_check` before a
consequential answer or action. A `no_match` result is a retry signal, not
proof that memory is absent.

## Scope and authority boundary

The example passes:

```text
--scopes read:summary,read:search
```

That excludes `write:candidate`, so `memory_propose` is denied even though the
tool remains discoverable. If proposal staging is intentionally required, add
`write:candidate`; proposals still remain pending and invisible to normal
queries until a human approves them with the memdsl review CLI. Do not grant
`write:auto` through a generic Harness overlay: automatic routing additionally
depends on a trusted host principal, verified workspace evidence, policy,
quota, and sampling controls that the generic stdio row does not attest.

Source declarations remain normative authority. Catalogs, indexes, MCP
payloads, and Harness tool names are derived projections. Neither mounting the
server nor retrieving a declaration changes its lifecycle status.

## Harness limitation

The official Harness MCP bridge currently exposes MCP tools only. memdsl MCP
resources and prompts, including `memdsl://file/{file_id}`, are therefore not
visible through that bridge. The tool surface remains complete enough for
bounded catalog/query/trace/explain/check workflows; use memdsl CLI or another
MCP client when raw resources are specifically required.

## Verify

```powershell
memdsl-mcp --inspect --workspace examples\alex --scopes read:summary,read:search
python -m pytest -q tests\test_deepseek_harness_compat.py
```

Then start Harness with the overlay and confirm its tool list contains
`mcp__memdsl__memory_catalog` and `mcp__memdsl__memory_query`. Query the
fictional workspace and confirm `memory_propose` is denied under the default
overlay scopes.

The repository also ships a path-safe, fictional stdio demonstration:

```powershell
python .\examples\deepseek-harness\demo.py
```

It queries `examples/alex`, reports the MUST constraints selected for a public
blog task, and proves that `memory_propose` is denied without
`write:candidate`. To re-render the 12.6-second GIF, install Pillow and run
`python .\examples\deepseek-harness\render_demo_gif.py`.

![memdsl DeepSeek Harness demo](assets/deepseek-harness-demo.gif)
