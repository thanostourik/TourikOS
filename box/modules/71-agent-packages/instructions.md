## Packages

- `python3` has PyYAML. In any folder, CommonJS `require('playwright')` and `require('typescript')`
  work, and Chromium is installed for Playwright. A repo's own copies win; ES `import` doesn't see them.
- A repo's own CLIs are not on `PATH`: run them through the package manager, for example `pnpm exec vp`.
- Everything else a script needs goes into the repo or a virtual environment.
