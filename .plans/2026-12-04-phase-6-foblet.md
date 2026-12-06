# Phase 6, step 7: foblet

Status: in progress. Since 2026-12-06 the module installs foblet's latest release when foblet is
missing, and builds nothing (Results, the release install). That ran in a throwaway container from
a clean start. The coding machine still runs foblet `88b1d28`, built by the module's first version
and wired in, and what the box could show of foblet's "Done when" list passed there on 2026-12-04.
Left: foblet's step 7, done by an agent: it moves the coding machine to a release and runs this
branch's `28-foblet` and `80-worlds` `apply` there. Phase: [2026-11-21-phase-6-egress-gate-secrets.md](2026-11-21-phase-6-egress-gate-secrets.md).

## Goal

The box installs foblet and uses it: `ssh`, `git`, commit signing, and service logins such as Jira
work in every session after a reboot with nobody typing, and the box user can't read the credentials
behind them.

foblet is its own tool in its own repo (`thanostourik/foblet`), and must not depend on TourikOS. Its
plan is `.plans/2026-12-06-foblet.md` in that repo, and this module is that plan's step 6. It was
first built for the plan before it, `.plans/2026-12-04-first-version.md`, as its step 10 and one
proof of its step 1. It adds the module `28-foblet`, and changes the world's launcher and
`27-ssh-keys`' check.

It replaces nothing in the gate. The gate, `tourikos-secret`, and the swap stay installed as they
are, in audit mode.

## Terms

- *World*, *box user*, *gate*: as in the phase file.
- *foblet user*: the system user `foblet`. The service runs as it and holds the credentials.
- *Signer*: the part of foblet that holds the SSH key and signs with it. It listens on the socket
  `/run/foblet/ssh.sock` and never hands the key out.
- *Local address*: an address on the box, such as `http://127.0.0.1:7412`, that stands for one
  git server over HTTPS. foblet forwards a request sent there, with the login added. Until
  2026-12-06 foblet used them for Jira too. Now Jira and other services go through foblet's socket
  `/run/foblet/api.sock`.
- *Host*: the box outside every world. A world has its own network, so `127.0.0.1` in a world is
  not the host's `127.0.0.1`.
- *Forward*: pasta, the program that gives a world its network, listens on a port inside the world
  and passes each connection to the same port on the host's loopback. The launcher asks for this
  with pasta's `-T`. T3's port is forwarded this way today.
- *Stand-in*: a throwaway program that plays foblet's part in the proof, because foblet doesn't
  exist yet.

## The proof

foblet's plan, step 1: "A TourikOS session, which runs in its own network space, reaches the signer
and a local address." Run on the coding machine on 2026-12-04. Scripts and outputs are in
`.plans/scratch/foblet/`.

**The stand-ins** (`up.sh`), all owned by a new system user, `tks-foblet-proof`:

- An `ssh-agent` with one key, on a socket in a folder of mode 700. The box user can't reach it.
- A signer (`signer.py`) on `/run/tks-foblet-proof/ssh.sock`. It asks the kernel which uid is on
  the other end, serves the box user's uid, and closes every other connection.
- A local address (`address.py`), a server on the host's `127.0.0.1:17411`. It looks up which uid
  owns the client's end of each connection, answers the box user with 200, and everyone else with
  403.

**Today, with no change** (`today.sh`), as the box user:

| | In a world | Outside every world |
|---|---|---|
| `ssh-add -L` through the signer | lists the key | lists the key |
| `ssh-keygen -Y sign`, then verify | good signature | good signature |
| `git commit -S` with that key | `G`, a good signature | `G` |
| The uid the signer saw | 1000, the box user | 1000 |
| The other user's key file, and its agent's own socket | `Permission denied` | `Permission denied` |
| `http://127.0.0.1:17411/` | **connection refused** | 200, client uid 1000 |
| `http://host.docker.internal:17411/` | 200, client uid 1000 | the name doesn't resolve |

- **The signer is reachable today.** A Unix socket is a file, and a world sees the host's `/run`,
  also a folder made after the world started. The socket shows as owned by `nobody` in a world, and
  nothing minds. A socket of mode 660 with the box user's group works too.
- **A local address is not.** A world reaches the host's loopback only under another name, and that
  name means nothing outside a world. One address has to work in both places, because git's system
  setting and the Jira tool's config are shared by all of them.
- **Other accounts are refused.** As `nobody`: the signer closes the connection, and the address
  answers 403. The kernel reports the real uid in both cases.
- **Other machines can't connect.** The address listens on `127.0.0.1` alone, and a connection to
  the box's public address and to its tailnet address is refused.

**With the change** (`enter-foblet`, a copy of the launcher that also forwards the ports it reads
from a foblet config):

| In a new world | Result |
|---|---|
| `http://127.0.0.1:17411/` | 200, client uid 1000 |
| The signer, as above | unchanged, all four rows pass |
| A port in the config with no listener on the host | connection reset |
| A program in the world that binds a forwarded port | `Address already in use` |
| A program in the world that binds any other port | works, and stays private to the world |
| T3 through its own forward | 200, as before |
| A world's start, medians of 10, five rounds | 143 to 155 ms with the change, 148 to 154 ms without |

A new world from today's launcher, run as the control, still gets `connection refused`.

**The name `localhost`** (`v4.sh`). pasta's forward listens on both of the world's loopback
addresses, `127.0.0.1` and `::1`, and can't be told to take one: `-T 127.0.0.1/17411` is
`Invalid port specifier`. So with a listener on the host's `127.0.0.1` alone:

- `curl http://localhost:17411/` fails in a world with `Connection reset by peer`. curl tries `::1`
  first, the world accepts there, and the host has nothing on `::1`. Outside a world the same
  command works, because `::1` is refused at once and curl falls back.
- Node's `fetch` and Python's `urllib` work in a world: they resolve `localhost` to `127.0.0.1`.
- With a second listener on the host's `::1`, curl works in a world too.

**ssh's config in a world** (`wiring-facts.log`). `ssh` refuses a root-owned file it reaches
through `Include` with `Bad owner or permissions`, because root's files show as owned by `nobody`.
The files directly in `/etc/ssh/ssh_config.d/` work: the launcher gives each world its own copy of
that folder.

**Cleanup.** `down.sh` stopped the four units and removed the user, its group, and the three
folders in `/run`. Nothing of the proof is left on the box.

## What this means for foblet

**foblet's design needs no change.** It must keep three things, all of which its plan already
implies:

1. Listen on the host's `127.0.0.1` and never on a wildcard address.
2. Write `127.0.0.1`, not `localhost`, wherever `foblet apply` writes a local address, such as
   git's setting.
3. Put its `ssh` setting in a plain file directly in `/etc/ssh/ssh_config.d/`, not in a file that
   one of those includes.

One small addition is worth making: **listen on `::1` too**, when the machine has it. Then
`http://localhost:<port>` works in a world for every client. Without it, the box's guidance says to
use `127.0.0.1`.

What foblet's thread should know about this box:

- **Ports.** The launcher reads the ports from `/etc/foblet/foblet.toml`: every line of the form
  `port = <number>`, as in foblet's plan. A port written another way, such as inside an inline
  table, is not forwarded.
- **Telling users apart works from a world.** The signer's peer uid and the owner of a local
  address's client socket are both the box user's uid. Every process of a world, and pasta itself,
  runs as that uid.
- **Ubuntu 26.04 sets `SSH_AUTH_SOCK` in the user's systemd manager at every start.** Its user unit
  `ssh-agent.socket` runs `systemctl --user set-environment SSH_AUTH_SOCK=%t/openssh_agent`. That
  replaces a value from `/etc/environment` for everything the manager starts, T3 and its sessions
  included ([SSH keys plan](2026-11-21-phase-6-ssh-keys.md), Results, `ssh` after a reboot). So
  `foblet apply` must mask that unit, or not rely on the variable. `ssh` and `git` over SSH can use
  `IdentityAgent` in `ssh`'s config. Commit signing can't: git runs `ssh-keygen -Y sign`, which
  finds the signer only through `SSH_AUTH_SOCK`.
- **This box has no signing config.** `git config --get-regexp 'gpg|sign'` prints nothing for the
  box user. Either `foblet apply` writes `gpg.format`, `user.signingkey`, and `commit.gpgsign`, or
  they go into the box user's own git config, as on any machine.
- **foblet's own traffic doesn't pass the gate.** The gate catches the box user's uid and its
  subuids. The foblet user is neither, like root.

foblet's README of 2026-12-04 took all of this in: it listens on `127.0.0.1` and `[::1]`, names
its signer in `/etc/ssh/ssh_config.d/50-foblet.conf` and in a script that git signs with, sets
git's signing itself, and reads `SSH_AUTH_SOCK` nowhere.

## Decisions this step made

The user was asleep, so these were decided without asking. Each is small to reverse.

1. **This is step 7 of Phase 6, not a new phase.** It gives back what the 2026-11-30 decision gave
   up: the box user can use the SSH key and can't read it.
2. **The launcher reads foblet's config.** It already reads T3's `server-runtime.json` for T3's
   port in the same way. So an address added with an edit and `sudo foblet apply`, as on any
   machine, reaches every new world with no box-only step. Not chosen: a list in a file of
   TourikOS's own, which a human would have to update with a box-only command.
3. **A forward, not another name.** Giving the host's loopback one name in a world and outside
   would make foblet print an address that only TourikOS understands.
4. **`27-ssh-keys` keeps its `apply` as it is** (changed on 2026-12-04, once foblet's README was
   written). foblet names its signer in `ssh`'s own config and in git's, and nothing of it reads
   `SSH_AUTH_SOCK`. So the variable keeps naming Ubuntu's agent, and the two don't meet. Only the
   module's `check` changes (Design).
5. **The module writes the config once and never again.** The addresses are the owner's, and they
   name the owner's services. They are added on the box, not in this repo.
6. **foblet is installed from its latest release, only when it is missing** (2026-12-06, foblet's
   decisions 8 and 18). After that the module never changes its version: the owner runs
   `sudo foblet update` by hand. A failed download or check is an error that stops the install,
   because the repo is public now and every box can reach it. Until 2026-12-06 the module built
   foblet from a pinned commit, because the repo was private and had no releases.
7. **TourikOS checks the release itself, with its own copy of the public key**
   (`28-foblet/release-key.pem`, foblet's `internal/cli/release-key.pem`). It checks, as foblet's
   README does: the signature of `SHA256SUMS`, the program's checksum in it, and that the program
   says it is the release's version. Fetching the key from foblet's repo would let whoever changes
   the repo change the key. A new key reaches the box only through this repo.
8. **`check` changes nothing in foblet.** It never adds an entry, edits the config, or restarts the
   service, because the service holds the owner's real key. It does sign two throwaway commits.
9. **A `foblet apply` that would point `ssh` at the signer waits for a `foblet status` that exits
   0. Once `ssh` is the signer's, `foblet apply` always runs.** On a box whose foblet has no key
   yet, pointing `ssh` at the signer would take it away from the keys the owner loaded into
   Ubuntu's agent, so the module prints a note with what to do instead. Once `ssh` is the signer's,
   the service reads a changed config only when `foblet apply` tells it to, and a `foblet status`
   that still shows the old config must not stop that. The module tells the two cases apart by
   `/etc/ssh/ssh_config.d/50-foblet.conf`, which `foblet apply` writes only when the config names
   a key (until 2026-12-06 by `/etc/foblet/gitconfig`, which a config with only git addresses
   writes too). A box whose config names no key then gets `foblet apply` only with a clean status.
   A `foblet apply` that fails after the wait stops the module with foblet's own message.
   The status is the running service's: a key added to the file shows in it only after a
   `foblet apply`, as it would for an owner who runs `sudo foblet apply` by hand.
10. **The first config signs every commit** (`sign_commits = true`), as the coordinator asked for
    this box. foblet's README names the price: git's setting is system-wide, so a commit by another
    account, root included, fails unless that account turns signing off for itself.

## Design

### `28-foblet/apply`

Files in the module: `apply`, `check`, `release-key.pem` (foblet's public release key), and
`foblet.toml` (the config's first content).

1. `ensure_packages git curl openssl`.
2. **The config.** `ensure_dir /etc/foblet 755 root`. When `/etc/foblet/foblet.toml` is missing,
   `apply` writes it, root's, mode 644, right before `foblet install` would write its own. On a box
   without foblet that is after the release passed its checks, so a failed download or check leaves
   no config:

   ```toml
   user = "<box user>"

   [ssh]
   keys = ["ssh-key"]
   sign_commits = true
   ```

   It never overwrites the file.
3. **The release, only when `/usr/local/bin/foblet` is missing** (Decisions 6 and 7):
   - The tag of the latest release, from `api.github.com/repos/thanostourik/foblet/releases/latest`.
   - Into a new root-only temp folder: `foblet-linux-amd64` or `-arm64`, `SHA256SUMS` and
     `SHA256SUMS.sig`, all from that tag. A failed download of any of them stops the module.
   - `openssl pkeyutl -verify` with `release-key.pem`; then the program's line of `SHA256SUMS`
     through `sha256sum --check`; then the program's `version` must print the tag. A failed check
     stops the module with an error that names it, and nothing is installed.
   - When foblet is there, none of this runs, whatever its version.
4. `install --user <box user>`, from the checked download, or else from the installed program:
   foblet copies itself to `/usr/local/bin/foblet`, creates its user, its store, and its unit, and
   starts the service. The installed program's own `install` changes nothing on a sound box, and
   brings back a unit or a service that a failed first install or a hand left disabled or
   stopped, without changing the version. A fresh install is one `changed:` line that names the
   version. The temp folder is removed.
5. `foblet apply` (Decision 9). Before one that points `ssh` at the signer, `foblet status` must
   exit 0. After an install
   that restarted the service, `apply` asks up to six times: each `foblet status` waits 5 s for
   Passbolt's first answer, and foblet itself gives Passbolt 30 s. Otherwise the module ends with a
   note that quotes the first problem `foblet status` names. A later `foblet apply` runs without
   asking: it makes the service read the config again and waits for Passbolt itself.
6. **Changes.** `install` and `apply` print nothing. So `apply` takes a checksum of what they leave
   behind before and after each: the program, the unit, the files `foblet apply` writes, the
   `foblet` user, whether the service is enabled, and its process id. A difference is one
   `changed:` line.

### `/etc/foblet/foblet.toml` on this box

The module's part is the five lines above. An address is added on the box, by an edit and
`sudo foblet apply`. The entries themselves are typed in by a human with `sudo foblet set` or come
from Passbolt. No agent gets them.

### `80-worlds/enter`

The outer half collects the ports for pasta's `-T`: T3's port as today, and every `port = <number>`
line of `/etc/foblet/foblet.toml` when that file is readable. With no port the value stays `none`.
A line counts only when the number is all it holds beside a comment, and is a port from 1 to 65535.
Each port is passed once. pasta refuses the whole list for one repeated or impossible port, and
then no world would start.
This is the change the proof ran. A port taken by a forward can't be bound in a world, and the same
port is taken on the host.

Since 2026-12-06 every local address is a git server's: foblet refuses one without `git = true`.
The signer, `api.sock` (which `foblet jira` uses), and `control.sock` are socket files in
`/run/foblet/`, which a world sees with no forward. So the forwards are the git addresses' ports
and T3's, nothing else.

A world gets the ports its config named when the world started. A session that is running when an
address is added reaches it after it starts again. The same holds for `ssh`'s setting: a world
copies `/etc/ssh/ssh_config.d` when it starts.

### `27-ssh-keys/check`

On a box where `/etc/ssh/ssh_config.d/50-foblet.conf` exists, its logins name the agent they test
with `-o IdentityAgent=`, the socket of Ubuntu's agent, where the check loads its throwaway key.
Without that, `ssh` there asks foblet's signer, which doesn't have the check's key. A setting on
the command line wins over `ssh`'s config. On a box without foblet the logins are as before, so the
check still shows that plain `ssh` finds the agent.

### Other files

- `26-secrets`' skill `secrets`: its SSH section says that on a box with foblet's `ssh` setting,
  `ssh`, `git` over SSH, and commit signing use a key that foblet holds, that `foblet status` names
  the key and the local addresses, that `ssh-add -l` doesn't list it, and that an address's port is
  taken in every session. Without that setting it says what it said before. The always-on text has
  73 bytes left, so nothing is added there.
- `box/test/gate`: its SSH criterion loads a throwaway key into Ubuntu's agent, which `ssh` on a
  box with foblet doesn't ask. So where `/etc/ssh/ssh_config.d/50-foblet.conf` exists, the login it
  hands the threads names that agent with `-o IdentityAgent=`, as `27-ssh-keys`' check does. The
  test VMs have no foblet (Decision 6), so the flow runs there as before.

### Known limits

- **A Docker container in a world** was not part of the proof. Nothing in the first version needs
  one to reach foblet.
- **An agent can reach an address's outside service with the gate in enforce**, whatever the
  allowlist says, because foblet's own traffic is not gated. That is what an address is for.
- **Use is not limited** (foblet's plan, Limits). foblet stops reading, not use.
- **`ssh-add -l` in a session lists Ubuntu's agent, not foblet's keys.** `foblet status` lists
  those.

## `28-foblet/check`

On a box without `/usr/local/bin/foblet`, the check is one failed line.

| # | What it shows | Passes when |
|---|---|---|
| 1 | The binary | `/usr/local/bin/foblet` exists, is root's, mode 755, and `foblet version` prints a release's version (`vX.Y.Z` or `vX.Y.Z-rc.N`), not `dev` |
| 2 | The user | `foblet` is a system user with no login shell, and the box user is not in its group |
| 3 | The service | `foblet.service` is enabled and active, and its main process runs as `foblet` |
| 4 | The config | root's, mode 644, parses as TOML, `user` is the box user, and every address has a `port` |
| 5 | `foblet status` | answers the box user from a shell, the user manager, and a world, with exit 0 or 1. 1 means it reports a problem, such as a key that is missing |
| 6 | What the box user can't do | list `/var/lib/foblet`, also in a world; read the service's `/proc/<pid>/environ` or `mem`; signal it |
| 7 | The signer answers the box user | `ssh-add -l` on `/run/foblet/ssh.sock` lists keys or says it has none, from a shell, the user manager, and a world |
| 8 | The signer refuses others | the same as `nobody` gets neither answer |
| 9 | `ssh` uses the signer | `ssh -G` as the box user and in a world names the signer as its key agent |
| 10 | git signs through the signer | `git commit -S` in a throwaway repo makes a signature that verifies against `/etc/foblet/signing-key.pub`, from a shell and in a world. `skip` only while `foblet status` reports a problem and `foblet apply` left no signing key. With a clean status a missing key file fails |
| 11 | Each local address in the config | listens on loopback only, in foblet's service; a `TRACE` request from a world to `127.0.0.1:<port>` gets 405, which foblet answers itself once it has accepted the user, so nothing reaches the outside service; the same request as `nobody` gets 403. `skip` with no address |

Lines 9 and 10 are one `skip` when the config names no SSH key, and while `foblet status` reports a
problem and `foblet apply` has not run.

## Part B

On the coding machine, in two stages. The box is live, so nothing here restarts `t3code.service`,
and a module's `apply` runs directly, not through `box/install`.

1. **Stage 1, done on 2026-12-04** (Results): the module, the launcher's change, and foblet built
   from the pinned commit and installed. No `foblet apply`: foblet has no credentials yet, and other
   sessions on the box are pushing.
2. **Stage 2, done on 2026-12-04** (Results), after the coordinator connected foblet to Passbolt:
   the module's `apply` again, which then runs `foblet apply`; `80-worlds`' and `26-secrets`'
   `apply`; the checks; and what the box can show of foblet's "Done when" list, from a new world and
   from outside every world.
3. The peer review loop, with only the Claude reviewer. The pull request stays unmerged.
4. **Done on 2026-12-04** (Results): a bump of the pin to foblet's final commit, and a reinstall.

## Results

### Stage 1, 2026-12-04

Logs are in `.plans/scratch/foblet/` (`stage1-*.log`). foblet is pinned at `1da9950`.

- **The build and the install.** The module's `apply`, cut off before its `foblet apply` step,
  fetched the commit as the box user, built it as root (Go downloaded 1.26.10 and 12 modules), wrote
  the config, and ran `foblet install`: 3 changes. `go version -m /usr/local/bin/foblet` names the
  pinned commit with `vcs.modified=false`. `foblet.service` is enabled and active, and its process
  runs as `foblet`.
- **`foblet status` answers** outside a world and in one, and exits 1 with one problem: no entry
  for `ssh-key`.
- **The whole `apply`, run after that**, made 0 changes and printed its note: `foblet apply` was
  not run, because `foblet status` reports a problem. `/etc/ssh/ssh_config.d` and git's system
  config are as they were.
- **The check:** 16 ok, 0 failed, 1 skipped. The skip is lines 9 to 11.
- **The launcher from this branch**, run from the checkout: a world starts, T3 answers through its
  forward, and with no T3 and no address the world has no forward at all. The installed launcher
  is still the old one.
- **Not run yet:** `27-ssh-keys`' check. It switches the gate to enforce while it runs, and other
  sessions were working. It runs in stage 2, when its change matters.

### Stage 2, 2026-12-04

Logs: `stage2-*.log`. The coordinator had connected foblet to Passbolt and added the Jira address
to the config. `foblet status` exited 0 with `ssh-key` loaded from Passbolt.

- **The module's `apply` ran `foblet apply`:** 1 change. Right after it, `ssh -T git@github.com`
  greeted the owner and `git ls-remote` worked, outside a world and in a session that was already
  running. A second `apply` of `28-foblet`, `80-worlds`, and `26-secrets` made 0 changes.
- **`80-worlds`' `apply`** installed the launcher. It also replaced
  `/usr/local/lib/tourikos/unshare`, the box's copy of `/usr/bin/unshare`, which an Ubuntu update
  had changed since the last install.

What the box shows of foblet's "Done when" list, each from a new world and from outside every world
(`done-when.sh`, `push-proof.sh`, `gitlab-proof.sh`):

| | Result in both places |
|---|---|
| `ssh -T git@github.com` | greets the owner. `ssh -G` names `/run/foblet/ssh.sock`, and GitHub accepted foblet's key |
| A signed commit, pushed to a throwaway branch of this repo | git verifies it against `/etc/foblet/signing-key.pub`, GitHub says `verified=true reason=valid`, and the branch is deleted again |
| The Jira address, one request from the new world | `GET http://127.0.0.1:7411/rest/api/2/myself` with no login sent: 200 |
| `/var/lib/foblet`, and the service's `environ` and `mem` | `Permission denied`; a signal: `Operation not permitted` |
| The service's command line, and the box user's environment | `/usr/local/bin/foblet serve`; no variable that could hold a credential but `SSH_AUTH_SOCK` |
| `foblet list` | three lines from Passbolt, addresses and names only |
| The GitLab path | below |

- **The GitLab path, against a stand-in** (`git-standin.py`): a git server on the host's
  `127.0.0.1:18480` that answers 401 without its token. With the token saved by `sudo foblet set`
  and an address on port 7412 with `git = true`, `git clone` and `git push` of the server's own URL
  worked in a new world and outside, with no token and no credential helper on git's side. The
  server saw the right login on 17 requests, and both pushed branches arrived. The new world had
  forwards for 3773, 7411, and 7412. `http://localhost:7412` answered in the world too.
- **`foblet set` under a throwaway name:** `foblet list` showed `store tourikos-proof-entry` beside
  Passbolt's three, and the stand-in's login read `loaded from store` in `foblet status`, used at
  once with no restart. That an entry in the store wins over the same one in Passbolt was not
  shown: it needs a Passbolt item of the same name, and the names Passbolt has are the real ones.
  foblet's `lookup` asks the store first and returns what it finds.
- **Cleanup:** the stand-in's address, both entries, its server, and its files are gone.
  `/etc/foblet/foblet.toml` is byte for byte what the coordinator left.
- **Not met: no credential in the box user's files.** `~/.ssh/id_rsa` is still there, and its
  `.pub` has the fingerprint of the key foblet holds. `~/.ssh/id_ed25519` is there too, loaded in
  Ubuntu's agent. They are the owner's to remove. No file named after Passbolt is in the home
  folder or `/tmp`, and foblet's journal has no line that looks like a key or a password.
- **No check commits as root.** Every `git commit` in the checks runs as the box user, where
  signing works, so none needed a change. A commit by root does fail on this box now:
  `No private key found for public key "/etc/foblet/signing-key.pub"` (`proof/root-commits.log`,
  which also lists who runs each commit line).
- **The checks of the twelve modules that commit or that changed** (`stage2-checks.log`): 26, 28,
  30, 80 to 87, and 91. Eleven passed. `85-jobs` failed one line, a 20 s limit on two Codex turns
  that took 22.2 s while this step's other proofs ran. Run alone it passed, 51 ok, with 2.4 s on
  that line. `28-foblet`: 23 ok, 0 failed, 0 skipped.
- **`27-ssh-keys`' check, without its two gate lines.** The coordinator said to leave this check
  unrun, because it switches the gate to enforce and other sessions were working. The first review
  round then pointed out that its changed lines had never run. So a copy with the gate's path
  pointed at nothing ran on the box with foblet wired in: 15 ok, 0 failed, and the two gate lines
  skipped. The gate stayed in audit. The check as it is has still not run.
- **Not run:** `23-github`'s and `25-gate`'s checks, for the same reason.

### The review loop, 2026-12-04

Two rounds by Claude Fable 5.2 through Claude Code. Round 1 raised 9 findings, round 2 raised 7,
none above low in round 2. What changed:

- A repeated or impossible port in foblet's config no longer stops every new world, and a port
  line that is no plain number is not forwarded.
- A fetch that fails after the pin moved stops the install on a box that runs foblet, and the
  fetch has a second try with the user's own key agent.
- The note for a skipped `foblet apply` quotes foblet's own problem line, and after a restart the
  module gives Passbolt 30 s.
- The check proves a world reaches foblet with a `TRACE` request, checks the addresses also before
  `foblet apply` ran, and survives a config it can't read.
- `27-ssh-keys`' check names its agent only on a box with foblet's `ssh` setting.
- The skill says which case the reader is in.

Each fix ran on the box (`.plans/scratch/feature/foblet-module/proof/`).

### The final pin, 2026-12-04

foblet's review ended at `88b1d28`. Logs: `proof/pin-bump.log`, `proof/pin-bump-checks.log`.

- **The module's `apply` with the new pin:** 1 change, `foblet install, built from 88b1d28`. It
  fetched the commit through foblet's own signer, built it, and `foblet install` replaced the
  program and restarted the service. `foblet status` was clean on the way, so `foblet apply` ran
  and changed nothing. A second `apply` made 0 changes.
- **Right after it:** `foblet status` exits 0 outside a world and in a new one. `ssh -T
  git@github.com` greets the owner in both. One `GET http://127.0.0.1:7411/rest/api/2/myself` from
  the new world, with no login sent: 200.
- **The check's `TRACE` request still tells the cases apart** in the final foblet: 405 from foblet
  itself for the box user, 403 for another account, and a reset when nothing listens. None reaches
  Jira.
- **Checks:** `28-foblet` 23 ok, 0 failed, 0 skipped. `80-worlds` 83 ok, 0 failed, 0 skipped.

### The Codex review, 2026-12-05

One round by Codex (`gpt-6.2-sol`, effort high) on `b2e9aee`: 6 findings, 3 medium and 3 low, all
real. What changed:

- **A corrected config reaches the service through `box/install`.** The module skipped
  `foblet apply` whenever `foblet status` named a problem. But the service reads a changed config
  only on `foblet apply`, so a problem the owner had fixed in the file stayed. Now only the first
  `foblet apply` waits for a clean status (Decision 9).
- **`box/test/gate` names Ubuntu's agent** in its SSH login on a box with foblet.
- **A binary built from the pinned commit with local changes is replaced**, not reused.
- **Go is installed after the fetch worked**, not before.
- **The check fails when the status is clean and the signing key file is missing.** It was a `skip`.
- **The check's request as `nobody` is a `TRACE`** too, so a broken account check could never
  send a request to the outside service.

`sudo` asks for a password again on the box, so none of this ran as root. What ran, with logs in
`.plans/scratch/feature/foblet-module/dry-run/`:

- **The module's `apply`, nine cases** (`dry-run.log`): the real script in a private mount
  namespace, with stand-ins for `foblet`, `go`, `git`, and the package and service commands. A box
  where `foblet apply` ran before and whose status names a problem: `foblet apply` runs. A first
  time with a problem: the note, six status tries after an install that changed something, and no
  `foblet apply`. A binary with local changes: fetch, Go, build. No binary and no fetch: the note,
  and Go is never asked for. An old binary and no fetch, or a later `foblet apply` that fails:
  exit 1.
- **The check, four cases** (`check-dry-run.log`): the real script against the real service, with
  the box user standing in for root, `nobody`, and a world. No SSH key in the config: one `skip`.
  A status problem and no key file: `skip`. A clean status and no key file: both signing lines
  fail. Its lines about owners and about another account can't pass that way.
- **The gate test's login** (`gate-ssh.log`): a stand-in `sshd` of the box user that accepts one
  throwaway key, loaded into Ubuntu's agent as the test does. The test's command as it was:
  `Permission denied`. With the option: `logged in as thanos`.

Left: `sudo box/modules/28-foblet/apply` twice and `sudo box/check 28-foblet` on the coding machine.
The request as `nobody` must give 403 there. `box/test/gate` switches the gate to enforce, so it
did not run.

### The pin `07c9279`, 2026-12-05

foblet moved four commits past `88b1d28`, on the owner's order: a local address now points the
links in a JSON answer at itself, and serves as an HTTP proxy for its own upstream, so Jira
attachments and Jira Cloud work. The pin follows.

- **Nothing the module relies on changed.** The diff `88b1d28..07c9279` touches only
  `internal/address/` and the README. The commands (`install`, `apply`, `status`), the config
  format with its `port = <number>` lines, the sockets, the listeners, and `go.mod` are as they
  were. The handler still checks the account first and answers `TRACE` itself right after, so the
  check's two requests get 403 and 405 as before.
- **The new commit fetches and builds** (`.plans/scratch/foblet/pin-07c9279/build.log`): fetched by
  its hash from GitHub as the box user, cloned, and built without root. The binary names
  `07c9279` with `vcs.modified=false`.
- **Not installed:** `sudo` asks for a password. A root shell runs
  `TOURIKOS_USER=<box user> box/modules/28-foblet/apply` from this branch's checkout. It prints
  `changed: foblet install, built from 07c9279` and restarts `foblet.service`.

### The release install, 2026-12-06

foblet's plan, step 6: install the latest release when foblet is missing instead of building it,
and keep only the forwards the git addresses need (Decisions 6 and 7, Design). The latest release
is `v0.1.0-rc.2`. The module's `commit` file is gone, and so are Go, the clone, and the box user's
fetch. `80-worlds/enter` needed no change: it forwards the `port =` lines of foblet's config, and
every local address is a git server's now.

Proof in a throwaway systemd container (Ubuntu 26.04, rootless Docker), with the module from this
branch run as root for a box user `thanos`:

- **Clean start:** no `foblet`, `curl`, `openssl`, `git`, or `go`, and no `/etc/foblet`.
- **First run**, exit 0, 27 s:

  ```text
  changed: apt install git curl openssl
  changed: /etc/foblet/
  changed: /etc/foblet/foblet.toml
  changed: foblet v0.1.0-rc.2, installed from its release
  note: foblet apply was not run, because foblet status reports: ssh-key PROBLEM: no entry for "ssh-key" in the store, and Passbolt is not connected. When that is fixed, run sudo foblet apply
  ```

  `foblet version` prints `v0.1.0-rc.2`. `/usr/local/bin/foblet` is root's, mode 755, and its
  SHA-256 is the `foblet-linux-amd64` line of the release's `SHA256SUMS`. `foblet.service` is
  enabled and active as the `foblet` user. No temp folder is left, and there is no Go.
- **Second run:** the same note, exit 0. A checksum of the binary, the unit, `/etc/foblet`, the
  service's PID and restart count, and the files and modes under `/etc/foblet`, `/var/lib/foblet`,
  `/usr/local/bin` and `/etc/ssh/ssh_config.d` is the same before and after.
- **With a throwaway key in the store** (`sudo foblet set ssh-key`): the third run prints
  `changed: foblet apply`, and the fourth prints nothing. As the box user, `ssh -G` names
  `/run/foblet/ssh.sock`, a commit is signed with a good signature (`G`), and `/var/lib/foblet`
  gives `Permission denied`.
- **Refusals**, with foblet removed and a copy of `apply` pointed at a local stand-in that serves
  the real release files: each stops with exit 1, nothing installed, the service inactive.

  ```text
  another release key        foblet v0.1.0-rc.2: SHA256SUMS is not signed with release-key.pem, so foblet was not installed
  one byte of the program    foblet v0.1.0-rc.8: foblet-linux-amd64 doesn't match SHA256SUMS, so foblet was not installed
  rc.2's files as rc.9       foblet v0.1.0-rc.9: foblet-linux-amd64 doesn't say it is v0.1.0-rc.9, so foblet was not installed
  the genuine rc.2           changed: foblet v0.1.0-rc.2, installed from its release
  ```

- **The check:** 14 ok. Its first two lines pass, and with a stand-in binary that prints `dev`
  the second fails. With no binary it is one failed line. The 7 lines that run in the user
  manager or in a world fail in the container, whose `user@` service doesn't start and which has
  no `80-worlds`. This change didn't touch them, and they passed on the coding machine
  (Results, the final pin).
- **Review, Codex (GPT-6.2 Sol), round 1:** three findings, all fixed and run in the same
  container. Gemini could not run (quota).
  - A first install whose `systemctl` steps failed was never finished, because a later run saw
    the binary and skipped `install`. Now the installed program's own `install` runs every time.
    With the service disabled and stopped: `changed: foblet install`, then enabled, active, still
    `v0.1.0-rc.2`; a run after it prints nothing.
  - `gitconfig` as the sign that `ssh` is the signer's: a config with only a git address, with a
    problem in `foblet status`, then a key added. The previous commit's `apply` ran `foblet apply`,
    which wrote `50-foblet.conf` for a key it could not load. Now: the note, and `ssh` untouched.
  - The check dropped an address with no `port` without a word. Now the config line fails with
    `addresses with no port: gitlab`.
- **Review, round 2:** one low finding, fixed: the downloads had no deadline, so a stalled
  transfer could hold `box/install`'s lock. Both `curl` calls now stop after 300 s.
- **Final run, at `a6e09fd`**, in a new container from a clean start (logs in
  `.plans/scratch/feature/foblet-module/proof/release-install/`): the first run, the second run
  with the same fingerprint, the check (12 ok; the 5 user manager and world lines fail as above),
  the three refusals, the interrupted install, the key added while the status has a problem, and
  the address with no port, all as above. The genuine release with a config foblet refuses is
  stopped by foblet's own `install` before it puts anything in place: `[address.gitlab]: "port"
  must be between 1 and 65535`, nothing installed. A local address without `git = true` is refused
  by `v0.1.0-rc.2` itself: `local addresses are only for git: add git = true`.
- **The forwards.** A world can't be started from inside a world, so the launcher's own block
  that collects the ports ran against a sample config with two git addresses, one with a comment,
  and one with port 99999: `pasta -T 3773,7413,7412` (T3's port and the two git ports).
- **From a world on the coding machine**, read only: `foblet status` exits 0, the signer lists one
  key, `/var/lib/foblet` gives `Permission denied`. The installed launcher there is `main`'s again
  (an `80-worlds` install from `main` replaced it), so the config's one port, the old Jira
  address 7411, is not forwarded. Step 7 installs this branch's with `80-worlds`' `apply`.
- **Cleanup after a blind redesign review**, on the owner's order: `apply` has one branch for a
  fresh install and one for an installed foblet, instead of one `install` call fed by two
  variables; it takes the release's architecture from `dpkg --print-architecture`; and `check`
  reads the config's values apart from its owner and mode, so a config with the wrong mode no
  longer turns the port and ssh lines into skips. In a new container from a clean start: run 1
  installs `v0.1.0-rc.2`, run 2 changes nothing, a disabled and stopped service comes back with
  `changed: foblet install`, a key and a git address give `changed: foblet apply`. With the config
  at mode 640, only the config line fails and the port, ssh and git lines still run.
- **Cleanup:** the container and its image were removed.

Not run: the module on the coding machine, which keeps its `88b1d28` service until foblet's step
7, and the test VMs' full install.

### Every failed download stops the install, 2026-12-06

The three release files came in one `curl` call, which reports only the last transfer's result.
A missing program or `SHA256SUMS` went unnoticed, and a later check stopped the install with the
wrong reason. `curl --fail-early` now stops at the first failed transfer, as the desktop repo's
install does. And the config was written before the download, so a failed install left
`/etc/foblet/foblet.toml` on a box without foblet. It is now written right before `foblet install`.

Proof in a throwaway systemd container (Ubuntu 26.04) with a copy of `apply` pointed at a local
stand-in for GitHub that serves the real `v0.1.0` files. Every failure exits 1. On `main` each
leaves `/etc/foblet/foblet.toml`. With this fix none leaves `/etc/foblet`, a program, a `foblet`
user, a unit, or a temp folder:

```text
case                       main                                                 this fix
no foblet-linux-amd64      foblet-linux-amd64 doesn't match SHA256SUMS          can't download foblet v0.1.0
no SHA256SUMS              SHA256SUMS is not signed with release-key.pem        can't download foblet v0.1.0
no SHA256SUMS.sig          can't download foblet v0.1.0                         can't download foblet v0.1.0
one byte of the program    -                                                    foblet-linux-amd64 doesn't match SHA256SUMS
release host refuses       -                                                    can't download foblet v0.1.0
stand-in stopped           -                                                    can't ask GitHub for foblet's latest release
genuine v0.1.0             -                                                    changed: foblet v0.1.0, installed from its release
```

The genuine install writes the config first, root's, mode 644, and foblet keeps it. The program
has the `SHA256SUMS` checksum, and the service is active. A second run changes nothing. With
foblet installed and the config deleted, the next run writes it again. The container and its image
were removed.
