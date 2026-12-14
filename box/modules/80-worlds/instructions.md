## Worlds

- Each T3 session gets its own world (`TOURIKOS_WORLD_ID` is set) with a private
  `localhost`: any port is free; T3's preview tools can't open it, `playwright-cli` can; a human
  needs `tourikos-preview <port>`.
  `tourikos-world <command>` starts one by hand.
- `ps` and `kill` reach only this session's processes, without its containers' (`docker ps`);
  `systemctl --user` doesn't work.
- Docker is this session's own, as on a PC: published ports answer on `localhost`; containers reach
  your servers on `0.0.0.0` or the gateway (`host-gateway`), not on `127.0.0.1` alone.
- Each world gets `$TOURIKOS_WORLD_MEMORY_MAX` of RAM and limited swap. Its containers share a
  separate cap. A command killed for memory exits 137.
