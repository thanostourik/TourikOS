## GitHub

- `git` and `gh` reach GitHub over HTTPS with the repo owner's token, chosen automatically. They
  get a placeholder; the box's gate puts the token in. `git@github.com:` remotes become HTTPS.
- "could not read Username" or a 401 from GitHub means the box has no token for that owner. Say so;
  don't retry or try to log in.
