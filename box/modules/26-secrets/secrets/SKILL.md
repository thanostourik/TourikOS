---
name: secrets
description: API keys, tokens, and SSH on this box. Use it when a task needs a credential, when a .env or config holds a tks_ placeholder, or when a request fails with a tourikos-gate: line. You use a secret's placeholder, and the box's gate swaps the value in.
---

# Secrets

Every connection you open passes the box's gate. The gate lets a host through only when it is on
the box's allowlist. Real secrets live where you can't read them.

## Placeholders

A secret's *placeholder*, such as `tks_stripe_key_5f3a9c1e2b7d4a60`, stands for its value. It is
not secret: copy it, print it, put it in a `.env`, a config file, or an environment variable, and
commit it.

```bash
tourikos-secret list      # <name> <placeholder> <host>...
```

Use the placeholder exactly where the value would go. The gate swaps it for the value only:

- in a request's headers, `Authorization: Basic` included;
- over HTTPS;
- to one of the hosts that `list` shows for that secret.

Anywhere else the placeholder stays a placeholder. So a key in the request's address (a path or a
query parameter), a key in a request body, or a key that signs the request (AWS), doesn't work this
way. Most hosts that take a key in a query also take it in a header: send it there. Tell the human
when a task needs one of the others.

On a host with a secret the gate refuses an `Authorization` header that isn't the box's own: a
token you got some other way is refused there.

The gate takes the value out of a response's headers, not out of its body. If a value shows up in a
body, don't print or store it, and tell the human.

## A refusal

A request the gate refuses gets status 403 and one line that starts with `tourikos-gate:`. The
line says why. For a host off the allowlist it names the command that would allow it. The request
was not sent. Retrying, or another tool, won't help.

```bash
tourikos-gate check api.example.com        # pass, decrypt, or refuse, and the rule behind it
tourikos-gate check tcp db.example.com:5432
tourikos-gate log --refused                # the last refused connections
```

A connection to a port with no rule is reset at once. A name off the list resolves to
`198.18.0.1`.

## SSH

When `/etc/ssh/ssh_config.d/50-foblet.conf` exists, `ssh`, `scp`, `git` over SSH, and commit
signing use a key that foblet holds: you can use it and can't read it. `foblet status` names it,
and `ssh-add -l` doesn't list it. `foblet status` also names the local addresses that stand for
git servers over HTTPS. The port of a local address is taken in every session.

Without that file, `ssh` uses the human's keys: those in `~/.ssh`, and those the human loaded with
`ssh-add` (`ssh-add -l` lists them). A key with a passphrase works only once the human has loaded
it.

With the gate in enforce, a server needs a `tcp` rule, or `ssh` fails with `Connection reset by
peer`.

## What only a human can do

You can't add a secret or a host: these need `sudo`. Stop and hand the human the exact
command:

```bash
sudo tourikos-secret set <name> --host <host>   # asks for the value, prints the placeholder
sudo tourikos-gate allow <host>                 # HTTPS and HTTP to that name
sudo tourikos-gate allow tcp <host>:<port>      # any protocol, such as ssh on 22
```
