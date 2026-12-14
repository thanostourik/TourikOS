## Toolchains

- `node`, `npm`, `pnpm`, `yarn`, `java`, `mvn`, `ant`, `php`, `psql`, `jq` and `python3` (also
  `python`) are on `PATH`. Don't install version managers.
- For a Node pin (`.nvmrc`, `.node-version`, `engines.node`, CI), use the closest of 20, 22 or 24
  (default), as in `PATH=/opt/node-22/bin:$PATH pnpm install`.
- `pnpm` and `yarn` honor `packageManager` without prompting.
- Use `mvnd` for repeated Maven builds or `./mvnw` if the repo pins Maven.
- Login shells put rustup's `~/.cargo/bin` on `PATH` if installed.
- Use `python3 -m venv .venv`. System `pip install` and `npm install -g` fail.
