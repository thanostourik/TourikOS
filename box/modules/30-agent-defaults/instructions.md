## No prompts

- Nothing on this box may wait for input. Editors fail at once: use `git commit -m`,
  `git commit --amend --no-edit`, `GIT_SEQUENCE_EDITOR=<script> git rebase -i`, and `crontab <file>`.
- Pagers are `cat`, git never asks for credentials, and `gh` never asks questions: pass flags.
- The shell is bash.
