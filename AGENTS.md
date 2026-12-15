# Coding instructions

Follow these instructions for every code change in this repository.

## Work in small features

- Read the relevant requirements and existing code before editing.
- Build one independently testable feature or fix at a time. Keep its implementation, tests, and necessary documentation together. Leave unrelated changes out of the feature.
- Preserve working behaviour, API contracts, and existing data unless the requested change explicitly alters them. Verify the feature through the entry point users and callers actually use.

## Put readability first

- Follow the repository's conventions. Use descriptive names, straightforward control flow, and consistent formatting.
- Reuse existing logic when it fits. Introduce abstractions when they make the code easier to understand and maintain.
- Use comments to explain non-obvious decisions or constraints. Keep the patch small enough for another developer to review confidently.

## Test every feature before pushing

- Test the happy path, relevant boundary and invalid inputs, and expected failure or fallback paths. Add focused automated coverage where existing tests miss the new behaviour or a regression it could cause.
- Run the applicable unit and integration tests, along with build, lint, and type checks available in the project. Exercise the working flows that the change could affect.
- Re-run the relevant checks after fixes or conflict resolution. Push only after the feature and its regression checks pass. If verification is blocked, pause the push and report what remains unverified.

## Commit and push each verified feature

- Review the working tree and staged diff. Stage only the files and changes belonging to the verified feature.
- Once checks pass, make a focused commit with a descriptive message. Push it to the intended remote branch and verify the push succeeded.
- Report the checks run and the commit and push outcome.

## Protect sensitive information

- Keep API keys, tokens, passwords, and private keys in ignored local environment files or the deployment secret store. Use placeholders in tracked examples such as `.env.example`.
- Before committing, check the staged diff for credentials, private data, sensitive configuration, and generated logs. Run the repository's secret scanner when available.
- Validate untrusted input at application boundaries. Keep credentials and privileged operations on the server, use the minimum necessary permissions, and keep sensitive values out of logs and fixtures.
- If a secret is exposed, flag it promptly so it can be revoked or rotated. Keep the secret value out of commit messages, reports, and chat.
