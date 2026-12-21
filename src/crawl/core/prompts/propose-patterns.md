{untrusted_note}

A code analysis looks for {what}. Its usual conventions found none in this repository, so it asks you where they are. These are the repository's file paths ({listed}):

{paths}

Propose .gitignore-style patterns, relative to the repository root, that select {what}. The analysis reads every file your patterns match, up to its budget, so prefer a directory and an extension over a pattern that matches everything.

{answer_shape}

Return at most {max_patterns} patterns in all. Patterns only: no commands, no code, no paths outside the repository. If none of the listed files are {what}, return an empty list.

Reply with YAML only:

{example}
