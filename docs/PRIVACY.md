# Privacy Policy

`serum-mcp` is a local MCP server. It runs entirely on your own machine and
makes no network requests of any kind.

## Data collection

`serum-mcp` does not collect any data. It has no analytics, no telemetry, no
crash reporting, and no update-check mechanism. There is no external service
this project talks to -- the codebase contains no HTTP client, no socket
usage, and no API key of any kind (see the [source on
GitHub](https://github.com/Celian-mrc/serum-mcp)).

## Data usage and storage

All work happens through local file I/O:

- It reads `.SerumPreset`, `.wav`, and wavetable files that already exist on
  your machine (your Serum presets/tables folders, and any sample
  folder you point it at).
- It writes new or edited `.SerumPreset` files, and occasionally a
  synthesized wavetable `.wav`, to your configured Serum presets/tables
  folders (see `SERUM_PRESETS_PATH` / `SERUM_TABLES_PATH` in the README).

The optional audition tool also reads selected backing and reference audio.
It keeps a local reel, shortlisted preset copies, paths, parameters, metrics
and any submitted ratings under `SERUM_AUDITION_DIR` (default
`~/.cache/serum-mcp/auditions`). Delete individual run directories to
remove this history. The in-memory synthesis cache ends with the server.

## Third-party software and MCP clients

The optional host runs the locally installed Serum plugin in a separate
process. Its licensing and network behavior are governed by its vendor.
The MCP server returns tool results to your client. The client may send
these results, including file paths and preview audio, to its model provider.
Use `inline:false` to return a local path without the audio block.
