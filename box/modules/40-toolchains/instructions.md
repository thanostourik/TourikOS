## Toolchains

- `node`, `npm`, `pnpm`, `yarn`, `java`, `mvn`, `ant`, `php`, `psql`, `jq`, and `python3` (also as
  `python`) are on `PATH`. Don't install version managers.
- A repo that pins another Node (`.nvmrc`, `.node-version`, `engines.node`, the CI file) runs with
  that Node first on `PATH`: `PATH=/opt/node-22/bin:$PATH pnpm install`. Shipped: `/opt/node-20`,
  `/opt/node-22`, and `/opt/node-24`, the default. Use the nearest one.
- `pnpm` and `yarn` run the version in the repo's `packageManager`, with no prompt.
- Use `mvnd` for repeated Maven builds in a session. Keep using `./mvnw` when the repo pins Maven.
- Rust, when a person has installed it with rustup, is in `~/.cargo/bin`, which login shells put
  on `PATH`.
- Python packages go into a virtual environment (`python3 -m venv .venv`); `pip install` on the
  system Python is refused. `npm install -g` fails too.
