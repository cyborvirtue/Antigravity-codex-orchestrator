# Task Brief Template (Sent from Orchestrator to Codex)

When writing `--prompt-file` for `exec-run` or `queue-run`, use this concise structure so Codex stays scoped, verifiable, and easy to review.

```markdown
## Objective
<1-3 sentences stating the concrete goal and why it matters.>

## Scope & Boundaries
- Target repository / directory: `<path>`
- Allowed files / modules to modify:
  - `<path/to/file_or_dir>`
- Do NOT modify:
  - `<out-of-scope files, configs, unrelated refactors>`

## Requirements & Acceptance Criteria
1. <Concrete functional requirement>
2. <Edge case / compatibility constraint>
3. <Code quality / readability expectation>

## Required Verification
Before finishing, run and report the exact results of:
- `<test command, e.g. pytest tests/test_foo.py>`
- `<lint or typecheck command, if applicable>`

## Final Report Format (Token-Efficient)
End your turn with a concise summary (<= 15 lines; do NOT paste full code blocks already in git):
1. Changed files (1 line each)
2. Verification commands executed and exact pass/fail outcome
3. Remaining risks, assumptions, or blockers (if any)
```
