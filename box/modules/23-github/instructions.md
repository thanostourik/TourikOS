## GitHub

- `git` and `gh` reach GitHub over HTTPS with one token per repo owner, chosen automatically.
  `git@github.com:` remotes are rewritten to HTTPS.
- "could not read Username" or a 401 from GitHub means the box has no token for that owner. Say so;
  don't retry, and don't try to log in.
- Never print, copy, or commit a token.
