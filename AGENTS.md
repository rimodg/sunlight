# Sunlight development

Use the Git repository whose origin is `rimodg/sunlight` on GitHub. Before editing, check the repository root, active branch, worktree status, and fetch and push destinations. A linked Git worktree shares this repository. Keep implementation work in tracked source files and their normal application entry points. Generated packages and extracted verifier files are outputs.

For each upgrade, run the relevant tests and review the staged changes. Include the implementation, required configuration, and reproducible tests in a focused commit. Keep credentials, raw captures with contact information, and unrelated work out of the public branch.

For authorized GitHub updates, push the development branch to origin and compare its remote commit ID with the tested local commit. Report the GitHub commit link, test results, and any work that remains local. If a push fails, preserve the local commit and report the blocker. Distinguish a development checkpoint from a merge into main and from product acceptance.
