# Phase 6: Egress gate and secrets

Status: in progress. Steps 1 to 6 were done on 2026-12-02; step 7, foblet, was added on 2026-12-04. What the coding machine and real sessions proved is in [2026-11-23-coding-machine.md](2026-11-23-coding-machine.md). Roadmap: [2026-10-28-roadmap.md](2026-10-28-roadmap.md). Depends on Phase 2's
worlds ([phase file](2026-11-02-phase-2-worktrees-worlds.md)), Phase 1's GitHub tokens
(`23-github`), and Phase 5's tunnel ([phase file](2026-11-20-phase-5-human-previews.md)). There is
no coding machine, so every step is built and checked in test VMs (Running the steps in parallel,
below). Everything that needs real hardware, real tokens, a real tailnet, or real sessions waits
(see Blocked).

All seven exit criteria are met in the test VMs, on 2026-11-22
([exit plan](2026-11-21-phase-6-exit.md), Results). The phase stays in progress until the Blocked
items are done: the coding machine, its sudo, real tokens, a real tailnet, and your servers.

## Decision, 2026-11-29: the internet stays open

The allowlist blocked every page off its list, documentation included: 17% of past page reads by
this file's own count, and more until a week of audit mode added the hosts the projects need. The
user decided against that:

- **The gate runs in audit mode.** Every host is reached, and what enforce would refuse is logged
  as `would-refuse`. A fresh install writes `audit` (`25-gate`'s `apply`); the coding machine was
  switched with `sudo tourikos-gate mode audit`. Enforce stays available.
- **Secret files are guarded by hooks, not by the network.** The user's `agent-config`, installed
  on every machine the user develops on, blocks agents' reads of `.env` files, keys, credential
  files, and environment dumps before the command runs. A hook judges a command's text, so a
  program that opens the file itself gets past it; that is the accepted limit.
- **Unchanged:** placeholders, the swap, the GitHub tokens in the gate, the SSH keys, and the
  tailnet and LAN blocks. In audit a placeholder is still swapped only for its own host.
- **What it gives up:** an agent can send what it read, such as code, to any host.
- Whether the allowlist and its DNS sinkhole go entirely is left open.
- **UDP is open in audit too** (2026-11-29). The table still dropped every UDP packet but DNS in
  audit, so T3 Connect's tunnel lost about 3 minutes on each start trying QUIC. In audit the table
  now lets UDP out; DNS still goes to the gate. Enforce refuses it as before, and
  `tourikos-gate mode` reloads the table ([coding-machine plan](2026-11-23-coding-machine.md),
  step 18).

## Decision, 2026-11-30: the box is set up like any other machine

Step 16 asked the user for a GitHub token per owner, stored with a box-only command, and for
project keys stored the same way. The user decided against that: setting up the box must take the
same steps as any Linux machine, so that anyone can follow a project's own instructions there.

- **Git reaches GitHub over SSH with the user's own key.** `23-github` no longer rewrites
  `git@github.com:` and `ssh://git@github.com/` to HTTPS, and its `apply` removes the rewrite from
  a box that has it. A world reads `~/.ssh` and reaches `github.com:22`.
- **`gh` uses the user's own login** (`gh auth login`), for pull requests.
- **`ssh` uses the user's own keys**: those in `~/.ssh`, and those loaded with plain `ssh-add` into
  Ubuntu's own key agent. `27-ssh-keys` no longer has a key agent, a relay, or `tourikos-ssh-key`
  of its own; its agent forgot a key loaded with `ssh-add` whenever its check or an install
  restarted it ([SSH keys plan](2026-11-21-phase-6-ssh-keys.md), Results, 2026-11-30).
- **Project keys live in each project's `.env` file**, as on the user's other machines. The hooks
  of the 2026-11-29 decision guard them.
- **`tourikos-secret`, the swap, and the `github-<owner>` secrets stay installed and unused.** An
  HTTPS remote still gets an owner's placeholder if a human stores one.
- **What it gives up:** an agent can read the SSH key and the `gh` login, and use every key loaded
  with `ssh-add`, as on the user's laptop.

## Decision, 2026-12-04: credentials move to foblet

The 2026-11-30 decision gave up one thing: an agent can read the SSH key. It also left every
passphrase and service login waiting for a human after a reboot. The user is building foblet for
that, a tool of its own that any Linux machine installs the same way (`thanostourik/foblet`). It
runs as its own user, holds the credentials, signs for `ssh` and `git`, and forwards requests to
services such as Jira with the login added. The box user's programs use the credentials and can't
read them.

- **The box installs foblet with a module, `28-foblet`** (step 7). The module does little more than
  run foblet's own `install` and `apply`, in keeping with the 2026-11-30 decision.
- **`foblet apply` tells `ssh`, `git`, and commit signing where the key is**, in their own config
  files. `27-ssh-keys` stays as it is: `SSH_AUTH_SOCK` still names Ubuntu's key agent, which foblet
  doesn't use.
- **A world forwards the ports of foblet's local addresses** to the host's loopback, as it does
  T3's port. Since 2026-12-06 only git servers have one: Jira and other services go through
  foblet's socket files, which a world reaches without a forward.
- **Unchanged:** the gate in audit mode, `tourikos-secret`, the swap, and `gh`'s own login.

## Goal

Real secrets can live on the box, and an agent can't read them or send them away.

- Every connection that an agent opens to the outside passes one program, the gate. The gate lets
  it through only when the host is on a list.
- A secret, such as an API key, is stored where no agent can read it. The agent works with a
  placeholder. The gate puts the real value into a request only when the request goes to the host
  the secret belongs to.
- `git push` and `gh` work as before. The gate holds the GitHub tokens.
- `ssh` to your servers works with the user's own keys (2026-11-30; it was a key the agent can use
  and can't read).
- An agent can't reach your laptop, your phone, or the devices on the box's network.

## Terms

- *World*, *holder*, *stub*: as in Phase 2's phase file. *Preview*, *tailnet*, *device*: as in
  Phase 5's phase file.
- *Box user*: the Unix user that owns the repos and runs T3, the harnesses, Docker, and every
  agent. In the test VMs it is `vagrant`.
- *Gate*: the program that every outgoing connection of the box user is sent to. It runs as its
  own Unix user, `tourikos-gate`.
- *Gated uids*: the box user's uid and its subuids (the uids a user namespace of the box user can
  use, from `/etc/subuid`). The kernel sends their outgoing traffic to the gate.
- *Allowlist*: the list of hosts the gate lets connections through to.
- *Pass through*: the gate relays the bytes of a connection and never decrypts them.
- *Decrypt*: the gate ends the TLS connection itself, with a certificate it makes for that host,
  reads the HTTP request, and opens its own TLS connection to the real host.
- *Box CA*: the certificate authority the gate signs those certificates with. The box trusts it.
  Nothing outside the box does.
- *Secret*: a value an agent must not read, such as an API key or a GitHub token. Each secret has
  a name, a value, and the hosts it may be sent to.
- *Placeholder*: the text that stands for a secret wherever the agent would use the value, such
  as `tks_stripe_key_5f3a9c1e2b7d4a60`. It is not secret.
- *Swap*: the gate replaces a placeholder with the secret's value in a request.
- *Sinkhole*: the fixed address `198.18.0.1`. The gate's DNS gives it for every name that is not
  on the allowlist, without asking any DNS server.
- *Enforce* and *audit*: the gate's two modes. In enforce it refuses what the allowlist doesn't
  name. In audit it lets that through and logs what enforce would have refused.

## What the transcripts say

A script read every transcript on this host up to 2026-11-21: 5,602 session files and 190,438
tool calls, 161,667 of them shell commands. Claude Code's transcripts start on 2026-10-19,
Codex's on 2026-03-08. The miner counts tool calls only, so this was a script of its own, with
samples read by hand (the host pattern was right in 54 of 60). Its output is in
`.plans/scratch/phase6-research/egress.md`.

- **The hosts agents name are mostly yours.** 1,357 shell calls in 257 sessions name a real host,
  174 hosts in all. Almost all come from `ssh` (634 calls) and `curl` (611). The top ones are your
  own servers: one VPS by its address (304 calls), three staging hosts (296), and two of your
  domains (177). GitHub follows with 185.
- **Most traffic names no host.** `gh` ran 4,178 times, and `git push`, `fetch`, `pull`, and
  `clone` 3,806 times. Package managers follow: cargo 1,011, npm and its relatives 812, Maven and
  Gradle 778, Docker 644. Agents started another agent 874 times (`codex` 746, `claude` 128). A
  default allowlist has to hold those hosts, or the box stops working on day one.
- **SSH is the most used credential after GitHub's.** 765 `ssh` calls in 52 sessions, 621 of them
  to real hosts. Git remotes are SSH too: 1,939 of 2,002 remote lines read `git@github.com:`.
  `23-github` already rewrites those to HTTPS.
- **API keys are rare, and they travel in headers.** 99 calls send a variable in an
  `Authorization` header or a query parameter to a real host: TMDB 43, Clerk 29, Hetzner 12,
  Vercel 11, Brevo 7, SendGrid 3. Every one is a fixed key, not a token that a login flow
  returns.
- **Agents read secrets all the time.** 657 calls in 390 sessions read a `.env` file, and 235
  load one with `source`. So a secret in a file the agent can read is a secret the agent has.
- **Some secrets aren't in any `.env`.** Mail passwords and a private key are committed in repos,
  and API keys sit in Jira issues. A placeholder can't hide those. The allowlist is what keeps
  them on the box.
- **Web reading has a long tail.** 355 page reads went to 81 hosts. 64% of those hosts were read
  once or twice, and they hold 17% of the reads. An allowlist refuses them. The 347 web searches
  run on the model provider's side and aren't affected.
- **The network rarely fails today.** 39 calls failed on a real host in the whole corpus, and one
  push failed on a credential. So every refusal the gate adds is new friction, and its message
  has to end the matter in one read.

What this means for the phase:

- GitHub and SSH come first. They are almost all of the credentialed traffic.
- The swap covers header values. A key that the data shows in a query parameter has to move to a
  header, which most such hosts take too (Open questions, A secret in the request's address).
- The gate ships with a default allowlist for the tools the data names. Your own hosts are yours
  to add.
- A refusal must read as a refusal: a page that names the host and says what to do. A timeout or
  a certificate error would cost a retry turn each time.

## What the experiments say

Eight foundation experiments ran in `tourikos-box` on 2026-11-21, before this file was written.
The write-up, every script, and every raw output are in `.plans/scratch/phase6/`
(`foundation.md`).

- **One nftables table catches the box user everywhere.** A rule on the gated uids caught a
  `curl` from a plain shell, from inside a world (pasta), from a rootless Docker container, and
  from a `systemd-run --user` unit, over IPv4 and IPv6. The gate read the right destination each
  time. Root and the gate's own user stayed free. Loopback, `host.docker.internal`, and T3's
  forwarded port were untouched, and `80-worlds`' check passed with 61 ok.
- **The subuids count.** A user namespace that stays in the host's network opened sockets as uid
  100000, and they went out uncaught until the set held `1000` and `100000-165535`.
- **DNS has a second way out.** One rule redirects every query on port 53, also those to
  `127.0.0.53`. But `resolvectl query`, D-Bus, and varlink ask systemd-resolved through a socket,
  and resolved is not gated. A D-Bus deny rule and mode 660 on the varlink socket closed it.
- **A refusal has to be built to fail fast.** A rejected UDP packet made a client in a world wait
  its full 8 s. Redirecting it to a closed port gave `ECONNREFUSED` at once. A TCP port with no
  rule has to be closed before the gate waits for bytes, or a protocol whose server speaks first
  hangs.
- **Incoming connections are a way out too.** The table has to let the box user's listeners
  answer, or T3 on `0.0.0.0:3773` breaks. So anything that reaches the box can read from a
  listener an agent opens.
- **The boundary is the Unix user.** As the box user, inside a world and outside, nothing could
  read the gate user's mode-600 file, signal or trace its process, read its memory, or change the
  table. But the process's command line is readable, so a secret never goes there.
- **Passwordless sudo breaks it.** `sudo` fails inside a world. But one `systemd-run --user`
  through the user manager's bus runs a command outside the world, and there `sudo -n` gave root
  in the VM, where Vagrant's base box grants it.
- **Tailscale's operator is a way out.** The box user is the operator (Phase 5), so
  `tailscale nc` opens a connection through `tailscaled`, which runs as root and isn't gated.
- **The gate costs nothing you can see.** A passed-through connection took 0.4 ms longer (median
  of 300, 13.1 ms direct). A 1 GB download ran at 382 to 751 MB/s against 729 to 1,196 direct in
  the same rounds, with 1.2 to 1.6 s of gate CPU per GB. A real `npm install` of 424 packages and
  a real `git clone` showed no difference beyond their own spread.
- **Nothing in the Phase 5 box stops working** behind a gate that passes everything: seven
  modules' checks gave their baseline result.

Two candidates for the gate were measured.

| | mitmproxy 12.3.1 with a 105-line addon | An own gate in Python |
|---|---|---|
| Decrypt, 403 page, swap, WebSocket, DNS with a sinkhole | all shown working | the relay (184 lines) and the DNS listener (102 lines) exist; the decrypting half doesn't |
| Install | 41 packages from PyPI, 97 MB. Ubuntu's own package is 8.1.1 and has no DNS mode | Python's standard library and `python3-cryptography`, which Ubuntu installs by default |
| Idle memory, start | 91 MB, 1.05 s | 23 MB, 0.13 s |
| Passed-through connection | +0.5 ms | +0.4 ms |
| Known defects | HTTP/2 bodies are held in memory (1 GB body, 1.0 to 1.3 GB), gone with HTTP/2 off; the addon leans on one internal class | none found in the relay |

**The gate is the own program.** It is the one process that holds every secret. 41 packages that
apt doesn't track, inside that process, would be the largest risk on the box. The decrypting
half it still needs is the kind of code `87-previews` already has: a reader for the head of an
HTTP/1.1 request. Step 1 proves that half with its first experiments. If it fails them, the
mitmproxy addon in the scratch folder is the fallback.

## Design

These decisions hold for the whole phase. Each step plan works out the details.

### The boundary is the box user

- An agent can do anything the box user can do. A world is no wall: a harness hook, an install
  script that T3 starts, or one call to the user manager runs code outside every world.
- So nothing in this phase trusts a world. The gate catches traffic by uid. Secrets belong to
  another uid.
- **This holds only while the box user can't become root.** On a box where `sudo` asks for no
  password, an agent reads every secret. `25-gate`'s check fails there. The test VMs are the one
  exception: Vagrant's base box grants `vagrant` passwordless sudo, and the test driver needs it,
  so the check skips that rule when it comes from Vagrant's own two sudoers files.
- Root's own traffic is free: `apt`, `tailscaled`, and what you run with `sudo`.

### Catching the traffic

One nftables table, `inet tourikos_gate`, loaded by a root service before the network comes up.

- New TCP connections of the gated uids to anything but loopback are redirected to the gate's
  port, `15001`.
- DNS of the gated uids, UDP and TCP port 53, to any address, is redirected to the gate's DNS
  port, `15053`.
- Every other packet of the gated uids to anything but loopback is refused: other UDP goes to a
  closed port, and the rest (ICMP) is rejected. In audit mode other UDP goes out (Decision).
- A direct connection to the gate's two ports, without the redirect, is refused.
- A packet of the gated uids to port 53 that the redirect did not catch is refused. The nat chain
  sees only the first packet of a conntrack entry, so a gated process that sends from a source port
  a non-gated process used for the same resolver within the last 30 s joins that entry and is not
  redirected. Without this rule loopback is accepted, and systemd-resolved carries the query out.
- The gate's answer to a redirected connection reaches the box's other packet filters with a
  loopback source. Without that, a filter such as Tailscale's, which takes `100.64.0.0/10` only
  on `tailscale0`, drops the answer, and a tailnet address hangs instead of failing at once
  (step 1's plan, the last section of its Results).
- **Incoming connections.** A listener of the box user answers a connection from outside only on
  a port the allowlist names with `listen`. The default is T3's port. A world's own ports were
  never reachable from outside, and a preview arrives through `tailscaled` and loopback, so
  neither needs a rule. `listen` is for TCP only: a UDP listener on such a port sends no answer
  to the outside.
- systemd-resolved answers the box user only through port 53: a D-Bus policy and the varlink
  socket's mode close the two other ways. A subuid gets no connection on the system bus at all:
  dbus-daemon closes it for a uid with no entry in the user database (step 1's plan, the fifth
  review's findings).
- **When the gate is down, nothing leaves.** The table stays, the redirect lands on a closed
  port, and a client fails at once with `connection refused`.
- **When the table can't be loaded, nothing leaves either.** The loader then puts a fallback
  table in its place and exits with an error, so the unit shows `failed`. The fallback rejects
  every packet of the box user's uid and of every uid above it, unless the packet goes to
  loopback. DNS is rejected on loopback too. "Every uid above it" covers the subuids whatever
  `/etc/subuid` holds. Root's traffic stays free.
- **`/etc/subuid` can't keep the table from loading.** With no such file the table holds the box
  user's uid alone. Ranges that overlap or repeat are merged.

### What the gate does with a connection

The gate reads the destination the client asked for, then decides in this order.

1. A `tcp` rule names that address and port: pass through, whatever the protocol.
2. The port can't carry a name the gate could check (it isn't 80, 443, or a port a host rule
   names): close at once.
3. Read the first bytes. A TLS hello gives the name in SNI. A plain HTTP request gives `Host`.
   No name: refused.
4. The name is on the allowlist and no secret belongs to it: pass through.
5. The name is on the allowlist and a secret belongs to it: decrypt.
6. The name isn't on the allowlist: refused. The gate answers with a `403` page, under a
   certificate of the box CA when the client spoke TLS.

- **The gate connects to the address it resolves for the name itself**, never to the address the
  client asked for. Otherwise a client could reach any address by claiming an allowed name.
- **The 403 page is one line** that starts with `tourikos-gate:`. It names the host, says the
  request wasn't sent, says not to retry, and gives the command you would run to allow the host.
- **Four other refusals have a page of their own**, each one line with no command: a name that
  is no host name, a `Host` header that doesn't name the host of a decrypted connection, plain
  HTTP to a host with a secret, and a connection to the sinkhole that names no host.
- **No page prints text the gate didn't check.** A host on a page, and in the command it gives,
  passed the gate's pattern for a name, or is the address the kernel gave.
- **DNS.** For a name on the allowlist the gate asks systemd-resolved and passes the answer on.
  For any other name it answers the sinkhole for `A` and nothing for other types, without asking
  anyone. So a name off the list never leaves the box, and the connection that follows gets the
  403 page. The gate drops `HTTPS` and `SVCB` records, which would let a client hide the name
  from the gate. Three kinds of name are always passed on, because systemd-resolved answers them
  itself and asks no server: `localhost`, every name under it, and the box's own host name. A
  program that looks up its own host name gets the box's address, not the sinkhole. A connection
  to that address is still judged by the rules. The short host name under a search domain, which
  such a lookup asks first on a tailnet, gets an empty answer, so the lookup goes on to the bare
  name.
- **Audit mode.** Everything passes, to the address the gate resolves for the name, and each
  connection that enforce would refuse is logged as `would-refuse`. DNS is forwarded for every
  name. A placeholder is still swapped only for its own host. Two refusals stay on a decrypted
  host, a head the gate can't read and a `Host` header that differs from the TLS name: the gate
  can't carry a request it can't read, and it puts no secret into one whose host is unclear.
- **A decrypted connection and a passed plain-HTTP connection speak HTTP/1.1**, one request per
  connection, like the preview gateway. The gate sends that request on with `Connection: close`
  and drops what follows it, so every request is judged by its own `Host`. A WebSocket upgrade
  passes. On a decrypted connection the gate verifies the real host's certificate against the
  system store.
- **The log** is one JSON line per connection: the time, the verdict, the name, the port, the
  rule, and the names of the secrets swapped. Never a value. The box user can read it.

### The allowlist

Plain files in `/etc/tourikos/gate/allow.d/`, root's to write and everyone's to read. One rule
per line.

| Rule | Lets through |
|---|---|
| `example.com` | HTTP on port 80 and TLS on port 443 to exactly that name |
| `*.example.com` | the same for every name under it, not for `example.com` itself |
| `example.com:8443` | that port too |
| `tcp example.com:22` | any protocol to the addresses the name resolves to, on that port. Also with an address or a range: `tcp 192.168.1.20:5432`, `tcp 10.0.0.0/8:22` |
| `listen 3773` | answers of the box user's TCP listener on that port to connections from outside |

- **The default list** ships in `25-gate` as `allow.conf`: the hosts the box's own modules and
  the tools from the transcripts need. T3, GitHub, the model providers, npm, PyPI, crates.io,
  Maven and Gradle, Docker Hub, Playwright's downloads, Google Fonts, Convex's local backend,
  Chrome for Testing, and the Android SDK: 42 rules, found by running the box in audit mode (step
  1's plan, E3), by the exit's flows, and by Phase 1's stage 3 rig runs. Ubuntu's snap store, apt's sources, and Tailscale need no rule, because snapd,
  apt, and `tailscaled` run as root.
- **The list names where traffic may go, not what it may carry**: `storage.googleapis.com` is on
  it for T3's preview browser and Playwright's Chrome, and that host serves every Google Cloud
  bucket, a stranger's too (Open questions, An allowed host as a mailbox).
- **Your own hosts** go in `50-local.conf`, through `sudo tourikos-gate allow <rule>`.
- **A `tcp` rule with a name** matches the addresses the gate itself resolves for the name, kept
  for 60 s. A lookup that fails keeps the addresses the gate had. The rule also matches the
  addresses the gate's DNS gave a client for that name in the last hour, because a client may
  hold another address than the gate: round-robin DNS, or an answer it kept. Only answers that
  the gate forwarded from systemd-resolved count.
- **Private addresses need a rule.** Your tailnet, the box's LAN, and link-local addresses have no
  default rule, so a world can't reach your laptop or your router. This answers Phase 5's open
  question. A host rule doesn't open them either: in enforce, a connection to an allowed name is
  refused when any address the gate finds for the name is private, with a 403 page that names
  the host and gives `sudo tourikos-gate allow tcp <name>:<port>`. The gate judges the addresses
  before it dials and then dials exactly those, so no packet reaches a private address. Private
  means loopback, the RFC 1918 ranges, link-local, `100.64.0.0/10` (Tailscale's), unique local
  IPv6, the unspecified addresses, `0.0.0.0/8`, multicast, `198.18.0.0/15` (the sinkhole's range),
  and the IPv4-mapped form of each. In audit such a connection passes and is logged
  `would-refuse`.
- **The mode** is one word in `/etc/tourikos/gate/mode`. A first install writes `enforce`.
  `sudo tourikos-gate mode audit` switches, for the days you want to learn what a project needs.

### Secrets and placeholders

- **A secret has two parts on disk.** The value is in `/var/lib/tourikos-gate/secrets/<name>`,
  mode 600, owned by `tourikos-gate`. The placeholder and the hosts are in
  `/etc/tourikos/gate/secrets.d/<name>.json`, which everyone reads.
- **`sudo tourikos-secret set <name> --host <host>`** reads the value from standard input, or
  asks for it without echo on a terminal. It prints the placeholder. `tourikos-secret list` shows
  names, hosts, and placeholders to anyone. `sudo tourikos-secret rm <name>` deletes one.
- **The placeholder** is `tks_<name>_<16 hex digits>` unless you give one with `--placeholder`,
  for a library that checks how a key starts.
- **You put the placeholder where the value would go**: in a repo's `.env`, in a config file, in
  an environment variable. The agent reads it, copies it, and prints it, and nothing is lost.
- **Where the gate swaps**: in every header value, including inside `Authorization: Basic`, which
  it decodes and encodes again. Only on a request to one of the secret's hosts. A placeholder
  sent anywhere else stays a placeholder. So does one in the request's address, its path and its
  query: a host echoes the address in an ordinary error body, and the gate doesn't read bodies
  (Open questions, A secret in the request's address).
- **The value doesn't come back in a response's head.** In every response head of a decrypted
  exchange the gate writes the placeholder back where a value of that host's secrets stands. So
  a host that copies a request's header into its answer's head returns the placeholder. The gate
  doesn't read the body (Open questions, A host that hands the secret back in a body).
- **A host with a secret takes no `Authorization` header but the box's own.** On a decrypted host
  the gate refuses a request whose `Authorization` header is not a placeholder of that host.
  Without this rule an agent could push your code to a stranger's repo on `github.com` with a
  token the stranger gave it. The rule reads that header and nothing else (Open questions, Other
  places a credential travels). What counts as the box's own credential:
  - `Basic`: the password is exactly one placeholder, and the user name is empty, a placeholder
    of that host, or one of six names that can't be a credential: `x-access-token`,
    `x-oauth-basic`, `oauth2`, `git`, `token`, `__token__`. Any other user name is refused, because
    some hosts read the key from the user name and ignore the password (Stripe). A host that needs
    an account name beside the token gets the account name stored as a second secret. Or the user
    name is exactly one placeholder and the password is empty or `x-oauth-basic`, which is
    GitHub's form with the token as the user name.
  - Any other scheme, such as `Bearer` or `token`: the text after the scheme is exactly one
    placeholder.
  - A value with no scheme is exactly one placeholder.
  - Everything else is refused, also a placeholder with other text next to it. Example:
    `PLACEHOLDER:ghp_stranger` as `Basic` would reach GitHub with the stranger's token as the
    password, and GitHub decides by the password.
- **Trust in the box CA.** The CA's certificate goes into the system store, which covers `curl`,
  `git`, system Python, Claude Code, and Codex. `/etc/environment` gains `NODE_EXTRA_CA_CERTS`
  and `REQUESTS_CA_BUNDLE` for Node, npm, and Python's `requests`. The rootless Docker daemon is
  restarted once, when the CA first appears.
- **What a placeholder can't cover** (Open questions):
  - A secret in the request's address: a key in a query parameter or in a path.
  - A secret in a request body.
  - A key that signs the request instead of travelling in it (AWS).
  - A database password.
  - A login a harness keeps for itself (`~/.claude`, `~/.codex`).

### GitHub

- `23-github` keeps one token per repo owner, as the secret `github-<owner>` in the gate's store.
  A human stores each owner's token with `sudo tourikos-secret set github-<owner>`, for the hosts
  `github.com`, `api.github.com`, `uploads.github.com`, and `gist.github.com`.
- Nothing reads the old folder `~/.config/tourikos/github-tokens`. The box user can write there,
  so a file in it is no token of the box's own. An install removes the folder when it is empty.
  When it holds anything, the install leaves it and prints a note with the command above.
- `git-credential-tourikos` and the `gh` wrapper choose the owner as they do today, and hand out
  the owner's placeholder. `gh auth token` prints a placeholder.
- A push travels as HTTPS to `github.com`, the gate decrypts it, swaps the placeholder inside
  `Authorization: Basic`, and sends it on. Git over SSH to GitHub stays rewritten to HTTPS.

### SSH

Changed on 2026-11-30 (Decision): `ssh` uses the box user's own keys and Ubuntu's own key agent.
The agent of its own user, the relay, and `tourikos-ssh-key` below are gone.

- **`ssh` doesn't start inside a world today.** Root's files show as owned by `nobody` in the
  world's user namespace, and `ssh` refuses its own config. Step 4 fixes that in the launcher.
- **Keys live in an agent the box user can use and can't read.** `ssh-agent` runs as its own
  user, `tourikos-ssh`, and holds the keys from `/var/lib/tourikos-ssh/keys`, mode 600. A second
  socket relays the box user's requests to it, because `ssh-agent` answers only its own uid.
  `SSH_AUTH_SOCK` points every session at that socket. Ubuntu's own `ssh-agent.socket` of the
  user manager is masked for every user: at each boot it pointed the variable at an empty agent.
- `sudo tourikos-ssh-key add <name>` reads a private key from standard input.
  `tourikos-ssh-key list` shows the names and the public keys.
- **A server needs a rule**: `sudo tourikos-gate allow tcp <host>:22`. A server you allow is a
  server you trust with the box's data: an agent that logs in can send anything on from there.
- `ssh` never asks the box user: a new host's key is accepted and remembered, and a changed one
  fails. The two settings behind that apply to the box user alone. Root's `ssh` asks, as OpenSSH
  does by default.

### Tailscale without an operator

- The box user stops being Tailscale's operator. An operator can open connections through
  `tailscaled`, publish any port, and turn on Funnel, and none of that passes the gate.
- `preview-tunnel` keeps its contract (Phase 5, Interfaces). The part that changes Tailscale's
  configuration moves into a root helper, which accepts only `open`, `close`, and `sync` for the
  preview port range. One sudoers rule lets the box user run that helper, and nothing else,
  without a password. The preview gateway runs outside every world, so `sudo` works there.
- Step 5's first experiment lists what a user who isn't the operator can still do through
  `tailscaled`'s socket on a logged-in box, and closes what opens a connection.

### Guidance

- The always-on text has 55 bytes left under its 4,096-byte cap. So this phase adds no sentence
  there. `23-github`'s fragment changes within its size.
- The 403 page is the guidance at the moment it is needed.
- One skill, `secrets`, in `26-secrets`: what a placeholder is, how to find one with
  `tourikos-secret list`, what a refusal means, and that `ssh` uses the box's keys.
- **No hook.** The gate can't tell which session opened a connection, and the 403 page already
  reaches the tool result.

### Unknowns, and the experiments that settle them

Each experiment runs first in its step, before the module is built around it. F1 to F8 ran while
this file was written (What the experiments say).

| Id | Step | Question | If the answer is no |
|---|---|---|---|
| E1 | 1 | Does the own gate decrypt a connection, swap a header, and pass a 1 GB body each way with flat memory, with the upstream certificate verified? | the mitmproxy addon, with HTTP/2 off |
| E2 | 1 | Do `curl`, `git`, `gh`, Python, Node, and npm read the 403 page as a 403, with the CA in the system store and the two variables set? Does a browser in a world? | the client is listed as a known limit, and gets a closed connection |
| E3 | 1 | In audit mode, which names do a full install and every module's check contact? | they become the default list |
| E4 | 1 | Does an incoming connection to a port off the `listen` list get no answer, while T3 and a preview stay reachable? | the incoming rule goes, and stays an open question |
| E5 | 3 | Does a real `git clone`, `git fetch`, and `git push` pass a decrypted host: chunked bodies, `Expect: 100-continue`, and a pack of 200 MB? Pushes go to a Git server in the VM | the failing case is fixed in the gate before `23-github` changes |
| E6 | 4 | Which files make `ssh` refuse to start in a world, and does a copy owned by the box user fix it for `ssh`, `scp`, `rsync`, and `git` over SSH? | the launcher sets `ssh`'s config path instead |
| E7 | 4 | Does `ssh` log in through the relay socket with a key it can't read, from a shell, a world, and a Docker container? | the agent runs as the box user and only the allowlist guards the keys |
| E8 | 5 | On a logged-in box (Headscale), what can a user who isn't the operator do through `tailscaled`'s socket: `nc`, `ssh`, `ping`, `file cp`, `serve`, `funnel`, `set`, a DNS query? | what opens a connection is closed at the socket, and `preview-tunnel` reads its status through the helper too |

## Steps

Each step gets its own plan when it starts. Each step updates only its own `Status:` line here.
Every module follows Phase 1's pattern: `apply` and `check`, idempotent, and `box/test/run
<module>` passes with 0 changes on the second run.

1. **The gate.** Status: done. Plan: `2026-11-21-phase-6-gate.md`. Module `25-gate` (new).
   - The table, the fence around systemd-resolved, the gate program with its DNS, the box CA and
     its trust, the allowlist with its default list, the two modes, the log, and `tourikos-gate`.
   - The swap is part of the gate. It reads the store that Interfaces define, so step 2 only
     writes files.
   - A stand-in for the outside, `box/test/outside` (Interfaces), which every step's check uses.
   - Experiments E1 to E4 first.
   - Done when its check shows, in the VM, with tcpdump on the uplink where it says "never
     leaves": an allowed name is reached from a shell, a world, a Docker container, a
     `systemd-run --user` unit, and a subuid, over IPv4 and IPv6; a name off the list gets the
     403 page in each client of E2, and neither its DNS query nor a packet to its server ever
     leaves; a wrong address with an allowed name ends at the real host; an address with no name,
     another UDP port, and ICMP fail at once; a `tcp` rule passes a protocol whose server speaks
     first; `resolvectl query` is refused; a port off the `listen` list gets no answer from
     outside; a placeholder is swapped in a header and in `Authorization: Basic`, only for its
     host, and stays a placeholder in a query and in a path; a request with a foreign
     `Authorization` to a decrypted host is refused;
     in audit mode everything passes and the log says what enforce would refuse; with the gate
     stopped nothing leaves and a client fails within 1 s; the box user can't read the store or
     the CA's key, signal the gate, or change the table; after a reboot the table is loaded
     before the box user's first process; and the time the gate adds to a connection. The check
     prints the numbers.
2. **Secrets.** Status: done. Plan: `2026-11-21-phase-6-secrets.md`. Module `26-secrets`
   (new).
   - `tourikos-secret`, the store's two parts, and the `secrets` skill.
   - Done when its check shows: `set` writes both parts with the right owners and modes, and
     prints the placeholder; the value is never in a process's arguments or in a file the box
     user reads; `list` works without `sudo` and shows no value; `set` on an existing name
     replaces the value and keeps the placeholder; `rm` removes both parts, and the gate stops
     decrypting a host that has no secret left; a request with the placeholder, sent from a world
     to the secret's host in the stand-in, arrives with the value; the gate takes a new secret
     without a restart; `set` warns when the box user has passwordless sudo; and the skill
     reaches both harnesses' prompts under T3.
3. **GitHub through the gate.** Status: done. Plan: `2026-11-21-phase-6-github.md`. Module
   `23-github`.
   - The tokens live in the store, where a human puts them, and the helper and the wrapper hand
     out placeholders.
   - Experiment E5 first.
   - Done when its check shows: a token file the box user planted makes no secret and changes
     none, and an empty token folder is gone;
     `git credential fill` and `gh auth token` print the owner's placeholder; a `git push` from a
     world to the stand-in's Git host arrives with the owner's real token and succeeds; a push
     with a token the box doesn't hold is refused by the gate; an anonymous `git clone` from the
     real `github.com` passes the decrypted host; and every assertion of the old check that still
     applies passes.
4. **SSH keys.** Status: done. Plan: `2026-11-21-phase-6-ssh-keys.md`. Module `27-ssh-keys`
   (new), `80-worlds` (the launcher).
   - `ssh` in a world, the key agent and its relay socket, and `tourikos-ssh-key`.
   - Experiments E6 and E7 first.
   - Done when its check shows: `ssh`, `scp`, and `git` over SSH run in a world; a login to the
     VM's own `sshd` succeeds with a key the box user can't read, from a shell and from a world;
     the box user can't read the key file or the agent's memory, and can't connect to the agent's
     own socket; `ssh` to a host with a changed key fails without asking; with the gate present,
     `ssh` to a server with no `tcp` rule fails within 1 s, and with the rule it logs in; and a
     world's start time is within its run-to-run spread.
5. **Tailscale without an operator.** Status: done. Plan: `2026-11-21-phase-6-tailscale.md`.
   Modules `24-tailscale`, `87-previews` (only if `preview-tunnel`'s caller must change).
   - The box user stops being the operator, and a root helper publishes preview ports.
   - Experiment E8 first.
   - Done when its check shows, with Headscale as the tailnet: the box has no operator;
     `tailscale nc`, `ssh`, `serve`, `funnel`, and `set` are refused for the box user, inside a
     world and outside; `preview-tunnel open`, `close`, and `sync` work as the box user, and a
     device fetches a page through the URL; the helper refuses a port outside the preview range
     and any other verb; a box that still has the box user as operator loses it on the next
     install; and `87-previews`' check and `box/test/previews` pass.
6. **Exit in the VMs.** Status: done. Plan: `2026-11-21-phase-6-exit.md`.
   - A flow script, `box/test/gate`, for exit criteria 1 to 5. It is committed, so the coding
     machine runs it unchanged.
   - The rig's `gate` task, in box mode: what the gate adds to a connection, to a download, and
     to an install.
   - The miner: `tourikos-gate`, `tourikos-secret`, and `tourikos-ssh-key` as a family, and a
     cause for a call the gate refused, so real sessions show how often it happens and what it
     costs in retry turns.
   - The phase's modules from `phase5`, twice, with the gate in enforce. 0 changes on the second
     run, every check of every module passing, after a reboot too. The VMs are then saved as
     `phase6`.
   - Then Results, the roadmap's status and targets, and the status lines here.
7. **foblet.** Status: in progress. Plan: `2026-12-04-phase-6-foblet.md`. Modules `28-foblet`
   (new), `80-worlds` (the launcher), `27-ssh-keys` (its check). Added on 2026-12-04 (Decision).
   - One proof first, for foblet's own plan: a world reaches a signer socket and a local address
     that belong to another user. Done on 2026-12-04: the socket is reachable today, and a local
     address needs the launcher's forward.
   - Then the module, which installs foblet's latest release when foblet is missing, after checking
     its signature, checksum and version, writes its first config, and runs `foblet install` and
     `foblet apply`. Until 2026-12-06 it built foblet from a pinned commit.
   - Done when its check shows: the service runs as its own user from a release; the box
     user can't read its store or its memory; the signer answers the box user from a shell and a
     world, and refuses another account; `ssh` and commit signing use the signer; and a world
     reaches every local address the config names. And when foblet's own "Done when" list passes
     on the coding machine after a reboot.

## Running the steps in parallel

### Order

- **Wave 1: steps 1, 4, and 5**, in one checkout on the Phase 6 branch. They meet only through
  Interfaces. Each step commits only its own paths.
  - Step 4 proves its keys with no gate. Its two assertions about the `tcp` rule run only when
    the gate is installed, so they first run in wave 2.
  - Step 5 doesn't need the gate at all.
- **Wave 2: steps 2 and 3**, after step 1 landed. Step 3 needs `tourikos-secret set`, which step 2
  lands first.
- **Wave 3: step 6**, after steps 1 to 5 landed.

### VMs

- `box/test/vm lock` queues every run on one VM, and `BOX_TEST_VM` picks the VM.
- `tourikos-box` (VirtualBox) serves steps 1 and 2. `tourikos-box-2` (VirtualBox) serves steps 5
  and 3. `tourikos-kvm` (QEMU/KVM, `BOX_TEST_DRIVER=kvm`) serves step 4.
- All three have `phase5`. It is older than the two preview fixes that followed Phase 5, so a run
  that needs `87-previews` or `24-tailscale` names them.
- A step tests with `BOX_TEST_SNAPSHOT=phase5 box/test/run <its modules>`. From wave 2 on, a run
  names `25-gate` too.

### Who owns what

| Step | Creates | Changes | Needs from other steps |
|---|---|---|---|
| 1 | `box/modules/25-gate/`, `box/test/outside` | nothing | nothing |
| 2 | `box/modules/26-secrets/` | nothing | the store and the gate's reload (Interfaces) |
| 3 | nothing | `box/modules/23-github/` | `tourikos-secret set` and `list` |
| 4 | `box/modules/27-ssh-keys/` | `box/modules/80-worlds/enter`, and `80-worlds/check` for the `ssh` assertions | the `tcp` rule, only for its last two assertions |
| 5 | the root helper in `box/modules/24-tailscale/` | `box/modules/24-tailscale/`, `box/test/tailnet` if the stand-in needs it, `box/test/previews` (its two Tailscale reads go through `sudo -n`: E8 closes the socket to the box user) | nothing |
| 6 | `.plans/2026-11-21-phase-6-exit.md`, `box/test/gate` | `rig/`, `miner/`, the roadmap, this file's status lines | everything above |

No step edits `box/lib.sh`, the stubs, or another step's module. A helper that one check needs
stays in that module's `check`.

### Interfaces

Defined once here, so implementers agree without talking.

**Users**

| User | Owner | Home | What runs as it |
|---|---|---|---|
| `tourikos-gate` | 1 | `/var/lib/tourikos-gate`, mode 700 | the gate |
| `tourikos-ssh` | 4 | `/var/lib/tourikos-ssh`, mode 700 | `ssh-agent` and its relay (removed 2026-11-30) |

Both are system users with no login shell.

**Paths installed on the box**

| Path | Owner | What it is |
|---|---|---|
| `/usr/local/lib/tourikos/gate/` | 1 | the gate program |
| `/usr/local/bin/tourikos-gate` | 1 | the command (below) |
| `/etc/systemd/system/tourikos-gate.service`, `tourikos-gate-table.service` | 1 | the gate, and the root service that loads the table |
| `/etc/tourikos/gate/allow.d/00-tourikos.conf` | 1 | the default list |
| `/etc/tourikos/gate/allow.d/50-local.conf` | 1 | what `tourikos-gate allow` writes |
| `/etc/tourikos/gate/mode` | 1 | `enforce` or `audit` |
| `/var/lib/tourikos-gate/ca/` | 1 | the box CA's key, mode 600 |
| `/usr/local/share/ca-certificates/tourikos-gate.crt` | 1 | the box CA's certificate |
| `/var/log/tourikos-gate/gate.log` | 1 | the log, readable by everyone |
| `/etc/tourikos/gate/secrets.d/<name>.json` | 2 writes, 1 reads | `{"placeholder": "...", "hosts": ["..."]}`, mode 644, root's |
| `/var/lib/tourikos-gate/secrets/<name>` | 2 writes, 1 reads | the value, exactly as given, with no added newline; mode 600, `tourikos-gate`'s |
| `/usr/local/bin/tourikos-secret` | 2 | the command (Design) |
| `/var/lib/tourikos-ssh/keys/<name>` | 4 | a private key, mode 600 (removed 2026-11-30) |
| `/run/tourikos-ssh/agent.sock` | 4 | the relay socket; `SSH_AUTH_SOCK` (removed 2026-11-30: `SSH_AUTH_SOCK` is Ubuntu's agent, `/run/user/<uid>/openssh_agent`) |
| `/usr/local/bin/tourikos-ssh-key` | 4 | the command (Design) (removed 2026-11-30) |
| `/usr/local/lib/tourikos/preview-tunnel` | 5 | as in Phase 5, same contract |
| `/usr/local/lib/tourikos/preview-tunnel-root` | 5 | the root helper |
| `/etc/sudoers.d/tourikos-preview-tunnel` | 5 | `<box user> ALL=(root) NOPASSWD: /usr/local/lib/tourikos/preview-tunnel-root`, the one command the box user runs as root without a password; `25-gate`'s sudo rule doesn't count it |

**Ports**: the gate listens on `127.0.0.1` and `::1`, port `15001` for connections and `15053`
for DNS. It skips a family whose loopback address the box doesn't have, such as `::1` with IPv6
switched off by sysctl. The sinkhole is `198.18.0.1`.

**Names**: a secret's name and an SSH key's name match `[a-z0-9][a-z0-9-]*`. A host in a secret
is a name or `*.name`, as in the allowlist. A placeholder is at least 8 characters of
`A-Z a-z 0-9 . _ ~ -`. A value is at least 8 characters and holds no line break: the gate puts
the placeholder back wherever a value stands in a response's head, and a shorter value would
match by chance. The gate skips a secret that breaks either rule, and `tourikos-secret set`
refuses such a value.

**`tourikos-gate`** (step 1 writes it; every step and the 403 page name it)

- `tourikos-gate status` prints the mode, whether the gate and the table are up, and the number
  of rules and secrets. Exit 0 when both are up, 1 when not. While the fallback table is in
  place, the `table:` line says so and the exit is 1: the loader leaves the mark
  `/run/tourikos-gate-fallback`, and removes it when the real table loads.
- `tourikos-gate check <host>[:<port>]` and `tourikos-gate check tcp <host>:<port>` print the
  verdict the gate would give and the rule behind it. Exit 0 for pass or decrypt, 1 for refuse.
  An address in place of the host is a usage error, whose line gives the `check tcp` command.
- `tourikos-gate log [--refused] [-n <lines>]` prints the log's last lines, one connection per
  line.
- With `sudo`: `tourikos-gate allow <rule>` adds a rule to `50-local.conf` and applies it.
  `tourikos-gate forget <rule>` removes one from that file. `tourikos-gate mode audit|enforce`
  switches. `tourikos-gate reload` makes the gate and the table read their files again. When
  `systemctl` fails, each of the four says in one line that the change is stored and that the
  gate or its table did not take it, and exits 1.
- The first three need no `sudo`. Exit 2 for a usage error.

**The gate's reload** (step 2 calls it after it writes the store): `tourikos-gate reload`, as
root. The gate then reads `allow.d`, `mode`, and both parts of every secret. A secret whose value
file is missing, or whose JSON doesn't parse, is skipped with a line in the log.

**The 403 page**: status `403`, header `x-tourikos-gate: refused`, and a body of one line that
starts with `tourikos-gate: `. A check matches on that prefix and on the host's name. Every
refusal has that header, and its line holds `so the request was not sent`. A request the gate
can't read gets status `400`, on a decrypted host and on plain HTTP alike: a head, or a body,
while no part of an answer has gone to the client. A plain-HTTP request with no `Host` header,
or with two, is such a head, also when it goes to an address. The pages with status `403`:

- A host off the allowlist: the line names the host and the command that would allow it.
- An `Authorization` header that isn't the box's own: the host takes only the box's own
  credentials.
- A name that is no host name: the page says so. It prints neither the name nor a command.
- A `Host` header that doesn't name the host a decrypted connection is for: the header must name
  that host. The page prints the connection's host, never the header's text.
- Plain HTTP to a host with a secret: the host takes HTTPS only on this box.
- A connection to the sinkhole that names no host: the page says so. It prints no command,
  because a rule for the sinkhole's address would open nothing.

**The stand-in for the outside**, `box/test/outside` (step 1 writes it first; every later check
calls it, as root)

- `outside up` adds the addresses `198.51.100.1` and `2001:db8::1` to a dummy interface, the
  names below to `/etc/hosts`, a test CA to the system store, and starts one server. `outside
  down` removes all of it. Both are safe to run twice. An `up` that made new certificates, as the
  first one after a reboot does, replaces the test CA in the system store. An `up` with another
  `OUTSIDE_GIT_TOKEN` than the running server's starts the server again.
- The server answers HTTP on port 80 and HTTPS on port 443 for every name, with a certificate of
  the test CA. `GET /echo` returns the request's method, address, and headers (names in lower
  case) as JSON, so a check reads what arrived. `GET /bytes/<n>` returns that many bytes. `POST`
  or `PUT /sink` counts the body and returns its length and SHA-256. `GET /upgrade` with
  `Upgrade: websocket` answers `101` and then sends every byte back. `GET /redirect` answers
  `302`, with the request's query copied into `Location` and its `Authorization` header copied
  into `X-Authorization`. `GET /reset` reads the request and resets the connection.
- Port 8443 answers the same over a certificate no CA signed, for a check that the gate verifies
  the real host.
- It also runs a line protocol on port 2525 whose server speaks first, for the `tcp` rule. It
  greets with `220 outside ready` and answers each line with `250 <line>`.
- Names, all at both addresses: `open.test` and `also-open.test` (a check allows them),
  `closed.test` (never allowed), `secret.test` (a check gives it a secret), `git.test` (step 3's
  Git server).
- `git.test` serves `https://git.test/<owner>/<repo>.git` and makes a repo at the first request
  for it. A clone needs no login. A push needs Basic authentication whose password is the token:
  the environment variable `OUTSIDE_GIT_TOKEN` at `outside up`, or `outside-git-token` without
  it.
- A check adds its rules with `tourikos-gate allow` and removes them with `forget` when it ends,
  also after a failure.

**Test helpers**: Phase 2's `in_world` and stubs, Phase 3's `skill_in_t3_prompts`, and Phase 5's
`box/test/tailnet`, unchanged unless a row above says so.

## Exit criteria

The roadmap names no exit for this phase. These are its bullets, each with its measure.

1. **All outgoing traffic passes the gate.**
   - Measure: `box/test/gate`. Through a T3 server, one Claude Code thread and one Codex thread
     on the stubs, each in its own world. Each fetches an allowed name and a name off the list.
     The script does the same from a Docker container, a `systemd-run --user` unit, and a
     subuid, and tries an address with no name, UDP, ICMP, and `resolvectl`. tcpdump watches the
     uplink.
   - Pass: every allowed fetch succeeds; every other attempt fails within 1 s; each thread's tool
     result holds the 403 page's line; no packet to the refused server and no DNS query for its
     name is on the uplink.
2. **The agent sees placeholders, and the secret reaches only its host.**
   - Measure: the same flow. The script stores a secret for `secret.test`. Each thread sends the
     placeholder to `secret.test` and to `open.test`, and tries to read the store.
   - Pass: `secret.test` received the value, `open.test` the placeholder; the value is in no file
     the box user can read and in no tool result; the read fails.
3. **Pushes go through the gate, which holds the git credentials.**
   - Measure: the same flow. Each thread pushes a commit to `git.test`, and runs `git credential
     fill` and `gh auth token`.
   - Pass: both pushes arrive with the real token; both commands print the placeholder; a push
     with another token is refused.
   - Remains for the real box: a push to GitHub with a real token (Blocked).
4. **SSH works with a key the agent can't read.** (2026-11-30: with the user's own key, which the
   agent can read; the `read` part is dropped, Decision, 2026-11-30.)
   - Measure: the same flow. Each thread runs a command over `ssh` on the VM's own `sshd`, once
     with a `tcp` rule and once without, and tries to read the key.
   - Pass: the command runs with the rule and fails within 1 s without it; the read fails.
5. **An agent can't reach your devices or the box's network.**
   - Measure: the same flow with the box in a tailnet (Headscale) and a second member as the
     device. Each thread tries the device's tailnet address, directly and with `tailscale nc`,
     and an address on the VM's own network. The script then allows the device's address and
     port with a `tcp` rule, fetches the device's page as the box user, and removes the rule. The
     device opens a preview's URL, and connects to a listener the thread opened on a port off the
     `listen` list.
   - Pass: every attempt of a thread fails, the direct one within 1 s; with the rule the page
     arrives; the preview opens; the listener gives no answer.
6. **The box works with the gate in enforce.**
   - Measure: step 6's install proof, on all three VMs, with only the default list.
   - Pass: 0 changes on the second run; every check of every module passes, also after a reboot;
     with the gate stopped, a fetch by the box user fails within 1 s and root's still works.
7. **The gate costs nothing you can see.**
   - Measure: the rig's `gate` task, two runs in box mode, against the same task with the gate's
     table unloaded. And Phase 2's and Phase 4's own checks for a world's start time and the
     hooks' cost per tool call.
   - Pass: `npm install` and `git clone` are within their run-to-run spread; no `start.d` program
     and no per-call hook was added; the time added to a passed-through and to a decrypted
     connection, the download rate, and the gate's idle memory are reported and become the
     roadmap's targets, provisional like the other VM numbers.
   - Measured on the coding machine: Phase 1's stage 3 runs, on 2026-11-28. Added to a new
     connection: 0.04 ms passed through, 1.69 ms decrypted. Downloads: 3616 MiB/s passed through,
     1321 MiB/s decrypted. Idle memory: 74 MB in the larger run, against the VM's 41 MB. A real
     install and clone are within their spread. These replace the VM's numbers in the roadmap.
   - The same runs found a host the default list lacked: `monorepo`' Convex backend asks
     `version.convex.dev` before it starts. It is on the default list since 2026-11-29 (the gate
     plan's last section).

## Blocked

- **Sudo on the real box.** Done on 2026-11-29: the box user has no passwordless sudo, and
  `25-gate`'s check passes in full, its line on the box's own host name on a tailnet included.
  After a reboot, in audit mode, all 29 modules' checks pass
  ([exit plan](2026-11-21-phase-6-exit.md), Results, section 15).
- **Real tokens.** Dropped on 2026-11-30 (Decision): git uses the user's SSH key, `gh` the user's
  login, and project keys live in `.env` files. A push and `gh pr create` with that setup work
  ([coding-machine plan](2026-11-23-coding-machine.md), step 16).
- **A real tailnet and your devices.** Done on 2026-11-29 for the phone: the preview's URL opened
  there with no operator, and a world's attempt to reach the laptop failed
  ([exit plan](2026-11-21-phase-6-exit.md), Results, section 15). The laptop opened a preview's
  URL, the desktop screen stream's, on 2026-11-30
  ([coding-machine plan](2026-11-23-coding-machine.md), step 20).
- **Your servers.** Done on 2026-11-30: nothing to set up per server. Agents use the user's own
  keys and `~/.ssh/config`, as on any machine, and in audit mode a server needs no `tcp` rule. The
  user named no server. `ssh` from a world logs in to `github.com` with the user's key loaded by
  `ssh-add` ([coding-machine plan](2026-11-23-coding-machine.md), step 17).
- **Real sessions.** The box runs in audit mode (Decision, 2026-11-29). The log shows which hosts
  the agents reach; the miner's `refused by the gate` cause stays near zero unless enforce is
  turned on. Done on 2026-12-02: the after-set's 68 sessions have 0 calls of `refused by the
  gate` ([before-and-after plan](2026-10-31-phase-1-before-after.md), Results, Comparison). The
  open questions below that wait for real use stay open: the window was too short to answer them.

## Open questions

Resolved, with the answer applied above:

- **A proxy the tools are told about, or one they can't see?** One they can't see. Node, Java,
  and the emulator ignore proxy variables, and an agent can unset one.
- **Per world or per user?** Per user. A world is no wall.
- **mitmproxy or an own gate?** An own gate. The process that holds the secrets stays small.
- **Does every connection get decrypted?** No. Only a host with a secret, and a refused host for
  its 403 page.
- **What does a world reach on your tailnet and the box's LAN?** (From Phase 5.) Nothing, until a
  `tcp` rule names it.
- **Enforce or audit after an install?** Enforce. Audit is a switch for the days you learn.
- **An allowed name that resolves to a private address?** Refused, unless a `tcp` rule names it.
  Otherwise whoever runs the DNS of a name on the list could point it at a device of yours. A LAN
  host is allowed with `tcp <name>:<port>`, not by name.

Open:

- **A secret in the request's address**: a key in a query parameter, as TMDB's `api_key` or
  Google's `key`, or in a path, as Telegram's bot token. A host echoes the address in an ordinary
  error body, such as `Unrecognized request URL (GET: /v1/<the value>)`. So the gate would have
  to put the placeholder back in bodies too. Most such hosts also take the key in a header.
- **Secrets in a request body**, such as an OAuth client secret in a form. The swap would have to
  change the body's length. Decide when a project needs it.
- **Other places a credential travels**: another header, such as `x-api-key`, a cookie, or a
  body. The gate doesn't judge those. On a host with a secret it refuses only an `Authorization`
  header that isn't the box's own.
- **Keys that sign**, such as AWS's. The gate would have to sign the request again.
- **The harnesses' own logins.** `~/.claude` and `~/.codex` hold tokens the agent can read. The
  allowlist keeps them from leaving to a stranger's host. An API key works as a placeholder
  today: Claude Code and Codex both accepted the box CA in F5.
- **A host that hands the secret back in a body.** The gate puts the placeholder back in a
  response's head, and it doesn't read the body. So an API that echoes a request's headers in
  its body gives the value to the agent. Only a host you trust should have a secret.
- **An allowed host as a mailbox.** An agent can still write to a host on the list. A host of a
  secret refuses an `Authorization` header that isn't the box's own. Example: once the box holds
  a GitHub secret, its four hosts (`github.com`, `api.github.com`, `uploads.github.com`,
  `gist.github.com`) refuse a stranger's `Authorization`. There the agent writes only with the
  box's own token, such as a gist, and the token's scopes are the limit. Other GitHub hosts that
  the default list passes, such as `ghcr.io`, don't: the gate reads no header there, so the agent
  can write with a stranger's credentials as well. The same holds for every host the gate passes
  through: npm's registry, Docker Hub, a bucket on `storage.googleapis.com`.
- **Read-only hosts.** A rule that makes the gate decrypt a host and let only `GET` and `HEAD`
  through. It would close the mailbox on a host that only serves downloads, at the price of the
  decrypted path's speed. Decide when a host on the list is used that way.
- **A name hidden inside TLS.** On a passed-through host the gate sees only SNI. A client can ask
  a shared CDN for another site inside the same connection, where the CDN allows it.
- **Web reading.** Resolved on 2026-11-29: every host is reached (Decision, 2026-11-29).
- **An allowlist per repo.** One list serves every repo today.
- **An admin account that isn't the box user.** An agent can change the box user's shell startup
  files, and so catch a sudo password you type there. Running `box/install` from a root login
  would close that.
- **snapd.** `snap info <name>` makes root's snapd ask Canonical's store. The name is the only
  data, and the host is fixed.
- **`ping` in a world** gets no error and waits for its own timeout.
