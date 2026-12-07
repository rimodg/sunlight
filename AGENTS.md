# Sunlight development

Use the Git repository whose origin is `rimodg/sunlight` on GitHub. Before editing, check the repository root, active branch, worktree status, and fetch and push destinations. A linked Git worktree shares this repository. Keep implementation work in tracked source files and their normal application entry points. Generated packages and extracted verifier files are outputs.

For each upgrade, run the relevant tests and review the staged changes. Include the implementation, required configuration, and reproducible tests in a focused commit. Keep credentials, raw captures with contact information, and unrelated work out of the public branch.

For authorized GitHub updates, push the development branch to origin and compare its remote commit ID with the tested local commit. Report the GitHub commit link, test results, and any work that remains local. If a push fails, preserve the local commit and report the blocker. Distinguish a development checkpoint from a merge into main and from product acceptance.

## Required engineering workflow for contributors and coding agents

Read [the engineering standard](docs/ENGINEERING_STANDARD.md) before implementation. Apply it to each user requirement. Preserve the user's scope and report any uncovered requirement. Trace the real production entry point. Write the expected outcome and a failing counterexample before fixing a defect. Keep new institutional acceptance cases separate from implementation tests.

Run `python scripts/engineering_gate.py` and the relevant regression suite. Run the previous accepted contracts using `--baseline <starting-commit>` when available. Never replace a failed condition with a weaker test, an exclusion, or a document. State which checks actually executed, every failure and skip, unresolved risks, commit and remote status. A green local run does not establish independent review, GitHub delivery, or acceptance by the user.
