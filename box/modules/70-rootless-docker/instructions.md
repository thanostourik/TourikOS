## Docker

- Docker is rootless: its daemon runs as this user, so `docker` needs no `sudo`. Files a container
  writes as its root user belong to you.
- A container that runs as another user, such as Postgres, leaves files you can't read or delete.
  Delete them through a container: `docker run --rm -v "$PWD:/d" <image> rm -rf /d/<folder>`.
- A search that walks into a Postgres data folder inside a repo prints `Permission denied`; ignore it.
- A container reaches this machine's `localhost` services at `host.docker.internal`, with
  `--add-host=host.docker.internal:host-gateway`.
