EVERY_TASK = ("clone", "install-cold", "install-warm", "build", "typecheck", "test", "git-status", "start",
              "start-desktop", "db-clone", "merge", "worktree")
ALL_REPOS = ("site", "desktop-app", "next-web", "spring-api", "monorepo")
PNPM_REPOS = ("site", "desktop-app", "monorepo")

VARIANTS = {
    "cpu-performance": {"module": "51-cpu", "file": "tmpfiles.conf", "kind": "tmpfiles", "tasks": EVERY_TASK},
    "git-untracked-cache": {"module": "52-git", "file": "gitconfig", "kind": "gitconfig",
                            "tasks": ("clone", "git-status", "merge", "worktree")},
    "package-caches": {"module": "53-package-caches", "file": "env", "kind": "env",
                       "tasks": ("install-cold", "install-warm", "worktree")},
    "build-cache": {"module": "54-build-caches", "file": "env", "kind": "env", "tasks": ("typecheck", "build", "worktree")},
    "eatmydata-all": {"module": "55-eatmydata", "file": "env", "kind": "env", "tasks": EVERY_TASK},
}


def cells(task, repos, strategy=None, measure="seconds", fs=None):
    return [{"task": task, "repo": repo, "strategy": strategy, "measure": measure, "fs": fs} for repo in repos]


CHANGES = {
    "51-cpu": {
        "variant": "cpu-performance",
        "claims": cells("typecheck", ("site", "next-web", "spring-api", "monorepo"))
        + cells("test", ("desktop-app", "spring-api", "monorepo")),
    },
    "52-git": {"variant": "git-untracked-cache", "claims": cells("git-status", ALL_REPOS)},
    "53-package-caches": {
        "variant": "package-caches",
        "claims": cells("worktree", ("monorepo",), "overlay", "correct")
        + cells("worktree", ("monorepo",), "zfs-clone", "correct", fs="zfs"),
        "skip_slower_on": {"zfs": [(task, strategy, repo) for task, strategy in (("install-warm", None), ("worktree", "plain"))
                                   for repo in PNPM_REPOS]},
    },
    "54-build-caches": {"variant": "build-cache", "claims": cells("worktree", ("monorepo",), "plain", "check")},
    "55-eatmydata": {"variant": "eatmydata-all", "claims": cells("install-warm", ALL_REPOS)},
    "pg-nosync": {"variant": "pg-nosync", "claims": cells("db-clone", ("spring-api",)), "phase": 2},
    "tmpfs-out": {"variant": "tmpfs-out", "claims": cells("build", ALL_REPOS), "phase": 2},
}
