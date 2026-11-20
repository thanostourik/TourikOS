## Worlds

- Each T3 session gets its own world (`TOURIKOS_WORLD_ID` is set) with a private
  `localhost`: any port is free; T3's preview tools can't open it, `playwright-cli` can; a human
  needs `tourikos-preview <port>`.
  `tourikos-world <command>` starts one by hand.
- In a world, a container's published port is at `host.docker.internal`.
- A command over `$TOURIKOS_WORLD_MEMORY_MAX` of memory dies (exit 137).
